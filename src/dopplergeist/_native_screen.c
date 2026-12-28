#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <math.h>
#include <fenv.h>
#include <float.h>
#include <stdint.h>
#include <string.h>

#include "_native_simd.h"

#define SCREEN_SAMPLES 48

/* NumPy reduces the contiguous weight vector and singleton trial rows with
 * this pairwise tree. Multiple selected trial rows are Fortran-contiguous in
 * the reference implementation and reduce serially along the sample axis. */
static double
pairwise_sum(const double *values, Py_ssize_t count)
{
    if (count < 8) {
        double result = -0.0;
        for (Py_ssize_t i = 0; i < count; ++i) result += values[i];
        return result;
    }
    if (count <= 128) {
        double r0 = values[0], r1 = values[1], r2 = values[2], r3 = values[3];
        double r4 = values[4], r5 = values[5], r6 = values[6], r7 = values[7];
        Py_ssize_t i = 8;
        for (; i < count - count % 8; i += 8) {
            r0 += values[i]; r1 += values[i + 1];
            r2 += values[i + 2]; r3 += values[i + 3];
            r4 += values[i + 4]; r5 += values[i + 5];
            r6 += values[i + 6]; r7 += values[i + 7];
        }
        double result = ((r0 + r1) + (r2 + r3)) + ((r4 + r5) + (r6 + r7));
        for (; i < count; ++i) result += values[i];
        return result;
    }
    Py_ssize_t half = count / 2;
    half -= half % 8;
    return pairwise_sum(values, half) + pairwise_sum(values + half, count - half);
}

static double
sample_sum(const double *values, Py_ssize_t count, int singleton)
{
    if (singleton) return 0.0 + pairwise_sum(values, count);
    double result = 0.0;
    for (Py_ssize_t i = 0; i < count; ++i) result += values[i];
    return result;
}

static int
get_array(PyObject *object, Py_buffer *view, int ndim)
{
    if (PyObject_GetBuffer(object, view, PyBUF_FORMAT | PyBUF_ND | PyBUF_STRIDES) < 0)
        return -1;
    if (view->ndim != ndim || view->itemsize != sizeof(double) ||
        view->shape == NULL || view->strides == NULL || view->format == NULL ||
        strcmp(view->format, "d") != 0 || !PyBuffer_IsContiguous(view, 'C') ||
        ((uintptr_t)view->buf % sizeof(double)) != 0 || view->suboffsets != NULL) {
        PyBuffer_Release(view);
        view->obj = NULL;
        return 0;
    }
    return 1;
}

static int
bound_row(const double *factor, const double *emission, Py_ssize_t full_count,
          const double *ridge, const double *weight, const Py_ssize_t *selected,
          Py_ssize_t count, int singleton, double sigma, double fraction,
          double high, double weight_sum, double *lower)
{
    double minimum = emission[0], maximum = emission[0];
    for (Py_ssize_t j = 1; j < full_count; ++j) {
        if (emission[j] < minimum) minimum = emission[j];
        if (emission[j] > maximum) maximum = emission[j];
    }
    double span = maximum - minimum, reference = (minimum + maximum) / 2.0;
    if (!(span > 1e-5) || !isfinite(span) || !isfinite(reference)) return 0;

    double x[SCREEN_SAMPLES], z[SCREEN_SAMPLES], y[SCREEN_SAMPLES], w[SCREEN_SAMPLES];
    double dual[SCREEN_SAMPLES], fraction_values[SCREEN_SAMPLES];
    double terms[5][SCREEN_SAMPLES];
    for (Py_ssize_t j = 0; j < count; ++j) {
        Py_ssize_t k = selected[j];
        x[j] = factor[k]; y[j] = ridge[k]; w[j] = weight[k];
        z[j] = x[j] * ((emission[k] - reference) / span);
        terms[0][j] = (w[j] * x[j]) * x[j];
        terms[1][j] = (w[j] * x[j]) * z[j];
        terms[2][j] = (w[j] * z[j]) * z[j];
        terms[3][j] = (w[j] * x[j]) * y[j];
        terms[4][j] = (w[j] * z[j]) * y[j];
    }
    double a = sample_sum(terms[0], count, singleton);
    double b = sample_sum(terms[1], count, singleton);
    double d = sample_sum(terms[2], count, singleton);
    double p = sample_sum(terms[3], count, singleton);
    double q = sample_sum(terms[4], count, singleton);
    double determinant = a * d - b * b;
    if (!isfinite(a) || !isfinite(b) || !isfinite(d) || !isfinite(p) || !isfinite(q) ||
        !isfinite(determinant) || !(determinant > (1e-10 * a) * d)) return 0;
    double alpha = (d * p - b * q) / determinant;
    double beta = (a * q - b * p) / determinant;
    if (!isfinite(alpha) || !isfinite(beta)) return 0;
    double two_sigma = 2.0 * sigma;
    if (!isfinite(two_sigma)) return 0;
    for (Py_ssize_t j = 0; j < count; ++j) {
        double residual = (y[j] - alpha * x[j]) - beta * z[j];
        fraction_values[j] = residual / hypot(sigma, residual);
        dual[j] = (two_sigma * w[j]) * fraction_values[j];
        terms[0][j] = x[j] * dual[j];
        terms[1][j] = z[j] * dual[j];
    }
    p = sample_sum(terms[0], count, singleton);
    q = sample_sum(terms[1], count, singleton);
    alpha = (d * p - b * q) / determinant;
    beta = (a * q - b * p) / determinant;
    if (!isfinite(alpha) || !isfinite(beta)) return 0;
    double max_fraction = 0.0;
    for (Py_ssize_t j = 0; j < count; ++j) {
        dual[j] -= w[j] * (alpha * x[j] + beta * z[j]);
        fraction_values[j] = dual[j] / (two_sigma * w[j]);
        if (!isfinite(fraction_values[j])) return 0;
        double magnitude = fabs(fraction_values[j]);
        if (magnitude > max_fraction) max_fraction = magnitude;
    }
    double scale = max_fraction / (1.0 - 1e-10);
    if (scale < 1.0) scale = 1.0;
    if (!isfinite(scale)) return 0;
    for (Py_ssize_t j = 0; j < count; ++j) {
        double f = fraction_values[j] / scale;
        dual[j] = (two_sigma * w[j]) * f;
        double conjugate = (((two_sigma * sigma) * w[j]) * (f * f)) /
                           (1.0 + sqrt(1.0 - f * f));
        terms[0][j] = x[j] * dual[j];
        terms[1][j] = z[j] * dual[j];
        terms[2][j] = dual[j] * y[j];
        terms[3][j] = conjugate;
        terms[4][j] = fabs(terms[2][j]);
        if (!isfinite(conjugate) || !isfinite(terms[2][j])) return 0;
    }
    double source_box = fabs(sample_sum(terms[0], count, singleton)) * high;
    double drift_box = fabs(sample_sum(terms[1], count, singleton)) * (fraction * high);
    double dual_y = sample_sum(terms[2], count, singleton);
    double conjugate = sample_sum(terms[3], count, singleton);
    double absolute_dual_y = sample_sum(terms[4], count, singleton);
    /* Every conjugate is nonnegative, so sum(abs(conjugate)) has the same
     * arithmetic as the already-computed conjugate sum. */
    double value = ((dual_y - conjugate) - source_box) - drift_box;
    double error = 1e-7 * ((((1.0 + absolute_dual_y) + conjugate) + source_box) + drift_box);
    if (!isfinite(value) || !isfinite(error)) return 0;
    double bounded = value - error;
    *lower = (bounded > 0.0 ? bounded : 0.0) / weight_sum;
    return isfinite(*lower);
}

#if DG_HAVE_AVX2_TARGET
#include "_screen_avx.h"
#endif

static PyObject *
loss_lower_bounds(PyObject *self, PyObject *args)
{
    PyObject *objects[5], *active_bytes = NULL, *valid_bytes = NULL, *lower_bytes = NULL;
    PyObject *result = NULL;
    Py_buffer views[5] = {{0}};
    int acquired = 0, supported = 1;
    double sigma, fraction, high;
    if (!PyArg_ParseTuple(args, "OOOOOddd", &objects[0], &objects[1], &objects[2],
                          &objects[3], &objects[4], &sigma, &fraction, &high)) return NULL;
    for (int i = 0; i < 5; ++i) {
        int status = get_array(objects[i], &views[i], i < 3 ? 1 : 2);
        if (status < 0) goto done;
        if (!status) goto unsupported;
        ++acquired;
    }
    Py_ssize_t full_count = views[0].shape[0], rows = views[3].shape[0];
    if (full_count < 3 || rows == 0 || views[1].shape[0] != full_count ||
        views[2].shape[0] != full_count || views[3].shape[1] != full_count ||
        views[4].shape[0] != rows || views[4].shape[1] != full_count ||
        !isfinite(sigma) || sigma <= 0.0 || !isfinite(fraction) || fraction < 0.0 ||
        fraction > 0.1 || !isfinite(high) || high <= 0.0) goto unsupported;
    if (rows > PY_SSIZE_T_MAX / (Py_ssize_t)sizeof(double) ||
        rows > PY_SSIZE_T_MAX / (Py_ssize_t)sizeof(Py_ssize_t) ||
        full_count > PY_SSIZE_T_MAX / (Py_ssize_t)sizeof(double) / rows) goto unsupported;
    const double *times = views[0].buf, *ridge = views[1].buf, *weight = views[2].buf;
    const double *factors = views[3].buf, *emissions = views[4].buf;
    Py_ssize_t distinct_count = 0;
    for (Py_ssize_t j = 0; j < full_count; ++j) {
        if (!dg_finite(times[j]) || !dg_finite(ridge[j]) || !dg_finite(weight[j]) ||
            weight[j] <= 0.0 || (j > 0 && times[j] < times[j - 1])) goto unsupported;
        if (j == 0 || times[j] != times[j - 1]) ++distinct_count;
    }
    if (distinct_count < 3) goto unsupported;
    double weight_sum = 0.0 + pairwise_sum(weight, full_count);
    if (!dg_finite(weight_sum) || weight_sum <= 0.0) goto unsupported;
    Py_ssize_t count = distinct_count < SCREEN_SAMPLES ? distinct_count : SCREEN_SAMPLES;
    Py_ssize_t selected[SCREEN_SAMPLES];
    double step = (double)(distinct_count - 1) / (double)(count - 1);
    for (Py_ssize_t j = 0; j < count; ++j) selected[j] = (Py_ssize_t)((double)j * step);
    selected[count - 1] = distinct_count - 1;
    /* With nondecreasing times, np.unique(..., return_index=True) keeps
     * exactly these first occurrences. Apply the reference linspace cap to
     * their ranks, then translate those ranks back to original columns. The
     * weight sum and emission span still use every original column. */
    Py_ssize_t rank = 0, next = 0;
    for (Py_ssize_t j = 0; j < full_count; ++j) {
        if (j == 0 || times[j] != times[j - 1]) {
            if (rank == selected[next]) {
                selected[next++] = j;
                if (next == count) break;
            }
            ++rank;
        }
    }

    active_bytes = PyBytes_FromStringAndSize(NULL, rows * sizeof(Py_ssize_t));
    valid_bytes = PyBytes_FromStringAndSize(NULL, rows);
    lower_bytes = PyBytes_FromStringAndSize(NULL, rows * sizeof(double));
    if (active_bytes == NULL || valid_bytes == NULL || lower_bytes == NULL) goto done;
    Py_ssize_t *active = (Py_ssize_t *)PyBytes_AS_STRING(active_bytes);
    char *valid = PyBytes_AS_STRING(valid_bytes);
    double *lower = (double *)PyBytes_AS_STRING(lower_bytes);
    /* Incomplete rows leave unused capacity. Never expose uninitialized byte
     * storage through the private extension's returned buffers. */
    memset(active, 0, (size_t)rows * sizeof(Py_ssize_t));
    memset(valid, 0, (size_t)rows);
    memset(lower, 0, (size_t)rows * sizeof(double));
    Py_ssize_t active_count = 0;
    Py_BEGIN_ALLOW_THREADS
    for (Py_ssize_t row = 0; row < rows; ++row) {
        const double *factor = factors + row * full_count;
        const double *emission = emissions + row * full_count;
        /* Last sample frequently lacks support. Still check every sample
         * before admitting any complete row to the original bound. */
        if (!dg_finite(factor[full_count - 1]) || factor[full_count - 1] <= 0.0 ||
            !dg_finite(emission[full_count - 1])) continue;
        int complete = 1;
        for (Py_ssize_t j = 0; j < full_count - 1; ++j) {
            if (!dg_finite(factor[j]) || factor[j] <= 0.0 || !dg_finite(emission[j])) {
                complete = 0;
                break;
            }
        }
        if (complete) active[active_count++] = row;
    }
    Py_ssize_t first_scalar = 0;
#if DG_HAVE_AVX2_TARGET
    if (active_count >= 4 && FLT_EVAL_METHOD == 0 && fegetround() == FE_TONEAREST &&
        DG_AVX2_AVAILABLE()) {
        for (; first_scalar + 4 <= active_count; first_scalar += 4) {
            if (!dg_bound4(factors, emissions, full_count, active + first_scalar,
                          ridge, weight, selected, count, sigma, fraction, high,
                          weight_sum, lower + first_scalar)) break;
            memset(valid + first_scalar, 1, 4);
        }
    }
#endif
    for (Py_ssize_t k = first_scalar; k < active_count; ++k) {
        Py_ssize_t row = active[k];
        if (!bound_row(factors + row * full_count, emissions + row * full_count,
                       full_count, ridge, weight, selected, count, active_count == 1,
                       sigma, fraction, high, weight_sum, &lower[k])) {
            supported = 0;
            break;
        }
        valid[k] = 1;
    }
    Py_END_ALLOW_THREADS
    if (!supported || active_count == 0) goto unsupported;
    /* Keep the retained evidence proportional to active rows. The Python
     * screen cache charges the returned array sizes, so capacity for skipped
     * rows must not remain hidden in their backing byte strings. */
    if (active_count != rows &&
        (_PyBytes_Resize(&active_bytes, active_count * sizeof(Py_ssize_t)) < 0 ||
         _PyBytes_Resize(&valid_bytes, active_count) < 0 ||
         _PyBytes_Resize(&lower_bytes, active_count * sizeof(double)) < 0)) goto done;
    result = Py_BuildValue("OOOn", active_bytes, valid_bytes, lower_bytes, active_count);
    goto done;
unsupported:
    Py_INCREF(Py_None);
    result = Py_None;
done:
    for (int i = 0; i < acquired; ++i) PyBuffer_Release(&views[i]);
    Py_XDECREF(active_bytes);
    Py_XDECREF(valid_bytes);
    Py_XDECREF(lower_bytes);
    return result;
}

/* Apply the existing public decisions to the original native evidence. The
 * caller computes both scalar-power thresholds with Python arithmetic after
 * this module has produced supported bounds. No selected sample, loss bound,
 * full clock row or rejection criterion changes here. */
static PyObject *
apply_trial_decisions(PyObject *self, PyObject *args)
{
    (void)self;
    PyObject *evidence, *rejected_bytes = NULL, *upper_bytes = NULL, *result = NULL;
    Py_ssize_t rows, groups;
    double limit, residual_threshold, score_floor, floor_threshold;
    if (!PyArg_ParseTuple(args, "Ondddnd", &evidence, &rows, &limit, &residual_threshold,
                          &score_floor, &groups, &floor_threshold)) return NULL;
    if (FLT_EVAL_METHOD != 0 || fegetround() != FE_TONEAREST || rows < 1 || groups < 1 ||
        groups > 1073741823 || rows > PY_SSIZE_T_MAX / (Py_ssize_t)sizeof(double) ||
        !isfinite(limit) || limit <= 0.0 || isnan(residual_threshold) || residual_threshold < 0.0 ||
        !isfinite(score_floor) || isnan(floor_threshold) || floor_threshold < -1.0 ||
        !PyTuple_CheckExact(evidence) || PyTuple_GET_SIZE(evidence) != 4) goto unsupported;
    PyObject *active_object = PyTuple_GET_ITEM(evidence, 0);
    PyObject *valid_object = PyTuple_GET_ITEM(evidence, 1);
    PyObject *lower_object = PyTuple_GET_ITEM(evidence, 2);
    PyObject *count_object = PyTuple_GET_ITEM(evidence, 3);
    if (!PyBytes_CheckExact(active_object) || !PyBytes_CheckExact(valid_object) ||
        !PyBytes_CheckExact(lower_object) || !PyLong_CheckExact(count_object)) goto unsupported;
    Py_ssize_t count = PyLong_AsSsize_t(count_object);
    if (count < 1 || count > rows || PyErr_Occurred()) goto unsupported;
    if (count > PY_SSIZE_T_MAX / (Py_ssize_t)sizeof(Py_ssize_t) ||
        PyBytes_GET_SIZE(active_object) != count * (Py_ssize_t)sizeof(Py_ssize_t) ||
        PyBytes_GET_SIZE(valid_object) != count ||
        PyBytes_GET_SIZE(lower_object) != count * (Py_ssize_t)sizeof(double)) goto unsupported;
    const char *active = PyBytes_AS_STRING(active_object);
    const unsigned char *valid = (const unsigned char *)PyBytes_AS_STRING(valid_object);
    const char *lower = PyBytes_AS_STRING(lower_object);
    Py_ssize_t previous = -1;
    for (Py_ssize_t i = 0; i < count; ++i) {
        Py_ssize_t row;
        double bound;
        memcpy(&row, active + i * sizeof(Py_ssize_t), sizeof(row));
        memcpy(&bound, lower + i * sizeof(double), sizeof(bound));
        if (row <= previous || row >= rows || valid[i] > 1 || !dg_finite(bound) || bound < 0.0)
            goto unsupported;
        previous = row;
    }
    rejected_bytes = PyByteArray_FromStringAndSize(NULL, rows);
    upper_bytes = PyByteArray_FromStringAndSize(NULL, rows * sizeof(double));
    if (rejected_bytes == NULL || upper_bytes == NULL) goto done;
    unsigned char *rejected = (unsigned char *)PyByteArray_AS_STRING(rejected_bytes);
    char *upper = PyByteArray_AS_STRING(upper_bytes);
    memset(rejected, 0, (size_t)rows);
    double missing = NAN;
    for (Py_ssize_t row = 0; row < rows; ++row)
        memcpy(upper + row * sizeof(double), &missing, sizeof(missing));
    fenv_t environment;
    if (fegetenv(&environment) != 0) goto unsupported;
    int restored = 1;
    Py_BEGIN_ALLOW_THREADS
    for (Py_ssize_t i = 0; i < count; ++i) {
        Py_ssize_t row;
        double bound;
        memcpy(&row, active + i * sizeof(Py_ssize_t), sizeof(row));
        memcpy(&bound, lower + i * sizeof(double), sizeof(bound));
        rejected[row] = valid[i] && bound > residual_threshold;
        if (floor_threshold >= 0.0) {
            double ceiling = (double)groups - sqrt(bound) / limit;
            double error = (64.0 * DBL_EPSILON) * ((double)(1 + groups) + fabs(ceiling));
            ceiling = nextafter(ceiling + error, INFINITY);
            /* np.maximum(0., x) propagates NaN and retains a second-operand
             * signed zero; C fmax would incorrectly erase a NaN here. */
            if (ceiling < 0.0) ceiling = 0.0;
            if (valid[i] && bound > floor_threshold && !rejected[row] &&
                isfinite(ceiling) && ceiling < score_floor)
                memcpy(upper + row * sizeof(double), &ceiling, sizeof(ceiling));
        }
    }
    restored = fesetenv(&environment) == 0;
    Py_END_ALLOW_THREADS
    if (!restored) goto unsupported;
    result = PyTuple_Pack(2, rejected_bytes, upper_bytes);
    goto done;
unsupported:
    if (PyErr_Occurred()) PyErr_Clear();
    Py_INCREF(Py_None);
    result = Py_None;
done:
    Py_XDECREF(rejected_bytes);
    Py_XDECREF(upper_bytes);
    return result;
}

static PyMethodDef methods[] = {
    {"loss_lower_bounds", loss_lower_bounds, METH_VARARGS,
     "Evaluate bounded observed-sample dual loss evidence, or return None."},
    {"apply_trial_decisions", apply_trial_decisions, METH_VARARGS,
     "Apply the original screen thresholds to native evidence, or return None."},
    {NULL, NULL, 0, NULL}
};

static struct PyModuleDef module = {
    PyModuleDef_HEAD_INIT, "_native_screen", NULL, -1, methods
};

PyMODINIT_FUNC
PyInit__native_screen(void)
{
    return PyModule_Create(&module);
}
