#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <math.h>
#include <fenv.h>
#include <float.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#include "_native_simd.h"

typedef struct {
    PyObject *validation_keys[17];
    unsigned long long scalar_calls, scalar_successes;
    unsigned long long batch_calls, batch_rows, batch_successful_rows;
    unsigned long long acoustic_batch_calls, acoustic_batch_rows;
    unsigned long long acoustic_fitted_rows, acoustic_incomplete_rows;
    unsigned long long irls_iterations;
} RidgeModuleState;

typedef struct {
    unsigned long long iterations;
} FitWork;

static const char *validation_names[] = {
    "support_fraction", "score", "f0_hz", "source_drift_hz", "source_drift_hz_s",
    "source_reference_emission_time_s", "source_span_s", "drift_bound_hz", "rmse_hz",
    "outlier_fraction", "sample_count", "independent_sample_count", "optimizer_success",
    "f0_range_hz", "quality", "source_drift_fraction", "drift_at_bound"
};

static int
get_vector(PyObject *object, Py_buffer *view)
{
    if (PyObject_GetBuffer(object, view, PyBUF_FORMAT | PyBUF_ND | PyBUF_STRIDES) < 0) {
        return -1;
    }
    if (view->ndim != 1 || view->itemsize != (Py_ssize_t)sizeof(double) ||
        view->shape == NULL || view->strides == NULL || view->format == NULL ||
        strcmp(view->format, "d") != 0) {
        PyBuffer_Release(view);
        view->obj = NULL;
        PyErr_SetString(PyExc_TypeError, "expected a native float64 vector");
        return -1;
    }
    return 0;
}

static double
at(const Py_buffer *view, Py_ssize_t index)
{
    double value;
    memcpy(&value, (const char *)view->buf + index * view->strides[0], sizeof(value));
    return value;
}

static double
clip(double value, double lower, double upper)
{
    if (value < lower) return lower;
    if (value > upper) return upper;
    return value;
}

static double
prominence_value(const Py_buffer *view, Py_ssize_t index, int single)
{
    const char *address = (const char *)view->buf + index * view->strides[0];
    if (single) {
        float value;
        memcpy(&value, address, sizeof(value));
        return value;
    }
    double value;
    memcpy(&value, address, sizeof(value));
    return value;
}

static double
prominence_kth(double *values, Py_ssize_t count, Py_ssize_t selected)
{
    Py_ssize_t left = 0, right = count - 1;
    while (left < right) {
        double pivot = values[left + (right - left) / 2];
        Py_ssize_t i = left, j = right;
        while (i <= j) {
            while (i <= right && values[i] < pivot) ++i;
            while (j >= left && values[j] > pivot) --j;
            if (i <= j) {
                double swap = values[i]; values[i] = values[j]; values[j] = swap;
                ++i; --j;
            }
        }
        if (selected <= j) right = j;
        else if (selected >= i) left = i;
        else break;
    }
    return values[selected];
}

static PyObject *
peak_local_prominence(PyObject *self, PyObject *args)
{
    PyObject *column;
    Py_ssize_t peak, radius;
    Py_buffer view = {0};
    if (!PyArg_ParseTuple(args, "Onn:peak_local_prominence", &column, &peak, &radius)) return NULL;
    if (PyObject_GetBuffer(column, &view, PyBUF_FORMAT | PyBUF_ND | PyBUF_STRIDES) < 0) return NULL;
    int single = view.format && strcmp(view.format, "f") == 0 && view.itemsize == sizeof(float);
    int wide = view.format && strcmp(view.format, "d") == 0 && view.itemsize == sizeof(double);
    if (view.ndim != 1 || !view.shape || !view.strides || (!single && !wide)) {
        PyBuffer_Release(&view);
        PyErr_SetString(PyExc_TypeError, "expected a native float32 or float64 vector");
        return NULL;
    }
    Py_ssize_t length = view.shape[0];
    if (peak < 0 || peak >= length || radius < 4) {
        PyBuffer_Release(&view);
        PyErr_SetString(PyExc_ValueError, "require a valid peak and radius of at least four bins");
        return NULL;
    }
    Py_ssize_t left = radius > peak ? 0 : peak - radius;
    Py_ssize_t left_end = peak < 3 ? 0 : peak - 3;
    Py_ssize_t right = length - peak <= 4 ? length : peak + 4;
    Py_ssize_t right_end = radius >= length - peak - 1 ? length : peak + radius + 1;
    Py_ssize_t count = left_end - left + right_end - right;
    if (count == 0) {
        PyBuffer_Release(&view);
        return PyFloat_FromDouble(0.0);
    }
    double local[512], *values = local;
    if (count > 512) {
        if (count > PY_SSIZE_T_MAX / (Py_ssize_t)sizeof(double)) {
            PyBuffer_Release(&view);
            return PyErr_NoMemory();
        }
        values = PyMem_Malloc((size_t)count * sizeof(double));
        if (!values) { PyBuffer_Release(&view); return PyErr_NoMemory(); }
    }
    Py_ssize_t destination = 0;
    int has_nan = 0;
    for (Py_ssize_t i = left; i < left_end; ++i) {
        values[destination] = prominence_value(&view, i, single);
        has_nan |= isnan(values[destination]);
        ++destination;
    }
    for (Py_ssize_t i = right; i < right_end; ++i) {
        values[destination] = prominence_value(&view, i, single);
        has_nan |= isnan(values[destination]);
        ++destination;
    }
    double result = NAN;
    if (!has_nan) {
        double upper = prominence_kth(values, count, count / 2);
        double lower = count % 2 ? upper : prominence_kth(values, count, count / 2 - 1);
        if (single) {
            /* Match NumPy's float32 mean and subtraction rounding. */
            volatile float sum = count % 2 ? (float)upper : (float)lower + (float)upper;
            float middle = count % 2 ? sum : sum / 2.0f;
            volatile float difference = (float)prominence_value(&view, peak, 1) - middle;
            result = difference;
        } else {
            double middle = count % 2 ? upper : (lower + upper) / 2.0;
            result = prominence_value(&view, peak, 0) - middle;
        }
    }
    if (values != local) PyMem_Free(values);
    PyBuffer_Release(&view);
    return PyFloat_FromDouble(result);
}

/* Match NumPy's float64 reduction tree rather than a serial running sum. */
static double
pairwise_sum(const double *values, Py_ssize_t count)
{
    if (count < 8) {
        double result = -0.0;
        for (Py_ssize_t i = 0; i < count; ++i) result += values[i];
        return result;
    }
    if (count <= 128) {
#if DG_HAVE_SSE2 && FLT_EVAL_METHOD == 0
        /* Exact NumPy reduction tree. Each lane keeps its own column sum.
         * Form adjacent pairs after the eighth-column accumulation. */
        __m128d a = _mm_loadu_pd(values), b = _mm_loadu_pd(values + 2);
        __m128d c = _mm_loadu_pd(values + 4), d = _mm_loadu_pd(values + 6);
        Py_ssize_t i = 8;
        for (; i + 8 <= count; i += 8) {
            a = _mm_add_pd(a, _mm_loadu_pd(values + i));
            b = _mm_add_pd(b, _mm_loadu_pd(values + i + 2));
            c = _mm_add_pd(c, _mm_loadu_pd(values + i + 4));
            d = _mm_add_pd(d, _mm_loadu_pd(values + i + 6));
        }
        __m128d ab = _mm_add_pd(_mm_unpacklo_pd(a, b), _mm_unpackhi_pd(a, b));
        __m128d cd = _mm_add_pd(_mm_unpacklo_pd(c, d), _mm_unpackhi_pd(c, d));
        __m128d halves = _mm_add_pd(_mm_unpacklo_pd(ab, cd), _mm_unpackhi_pd(ab, cd));
        double result = _mm_cvtsd_f64(_mm_add_sd(halves, _mm_unpackhi_pd(halves, halves)));
#else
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
#endif
        for (; i < count; ++i) result += values[i];
        return result;
    }
    Py_ssize_t half = count / 2;
    half -= half % 8;
    return pairwise_sum(values, half) + pairwise_sum(values + half, count - half);
}

static double
scalar_square(double value)
{
    /* Python float ** 2 calls libm pow. Keep that rounding, not x * x. */
    volatile double exponent = 2.0;
    return pow(value, exponent);
}

/* One arithmetic template serves strided, SSE2 and optional AVX2 rows.
 * Every SIMD lane retains scalar operation order; reductions remain shared.
 * AVX2 code is isolated behind a compiler target and runtime CPU check. */
#define DG_SOURCE_FIT source_fit_strided
#define DG_FIT_ROW fit_row_strided
#define DG_VALUE(view, index) at((view), (index))
#define DG_SIMD 0
#define DG_TARGET
#include "_ridge_fit_impl.h"
#undef DG_SOURCE_FIT
#undef DG_FIT_ROW
#undef DG_VALUE
#undef DG_SIMD
#undef DG_TARGET

#define DG_SOURCE_FIT source_fit_contiguous
#define DG_FIT_ROW fit_row_contiguous
#define DG_VALUE(view, index) (((const double *)(view)->buf)[index])
#define DG_SIMD DG_HAVE_SSE2
#define DG_TARGET
#define DG_VECTOR __m128d
#define DG_LANES 2
#define DG_LOAD _mm_loadu_pd
#define DG_STORE _mm_storeu_pd
#define DG_SET _mm_set1_pd
#define DG_MUL _mm_mul_pd
#define DG_ADD _mm_add_pd
#define DG_SUB _mm_sub_pd
#define DG_DIV _mm_div_pd
#define DG_SQRT _mm_sqrt_pd
#define DG_ANDNOT _mm_andnot_pd
#define DG_AND _mm_and_pd
#define DG_MASK _mm_movemask_pd
#define DG_LE _mm_cmple_pd
#define DG_GT _mm_cmpgt_pd
#include "_ridge_fit_impl.h"
#undef DG_SOURCE_FIT
#undef DG_FIT_ROW
#undef DG_VALUE
#undef DG_SIMD
#undef DG_TARGET
#undef DG_VECTOR
#undef DG_LANES
#undef DG_LOAD
#undef DG_STORE
#undef DG_SET
#undef DG_MUL
#undef DG_ADD
#undef DG_SUB
#undef DG_DIV
#undef DG_SQRT
#undef DG_ANDNOT
#undef DG_AND
#undef DG_MASK
#undef DG_LE
#undef DG_GT

#if DG_HAVE_AVX2_TARGET
#ifdef _MSC_VER
#pragma warning(push)
#pragma warning(disable:4752)  /* AVX2 guarded by the runtime check in fit_row. */
#endif
#include "_ridge_sums.h"
#define DG_SOURCE_FIT source_fit_avx2
#define DG_FIT_ROW fit_row_avx2
#define DG_VALUE(view, index) (((const double *)(view)->buf)[index])
#define DG_SIMD 1
#define DG_TARGET DG_AVX2_DISPATCH
#define DG_VECTOR __m256d
#define DG_LANES 4
#define DG_LOAD _mm256_loadu_pd
#define DG_STORE _mm256_storeu_pd
#define DG_SET _mm256_set1_pd
#define DG_MUL _mm256_mul_pd
#define DG_ADD _mm256_add_pd
#define DG_SUB _mm256_sub_pd
#define DG_DIV _mm256_div_pd
#define DG_SQRT _mm256_sqrt_pd
#define DG_ANDNOT _mm256_andnot_pd
#define DG_AND _mm256_and_pd
#define DG_MASK _mm256_movemask_pd
#define DG_LE(a, b) _mm256_cmp_pd((a), (b), _CMP_LE_OQ)
#define DG_GT(a, b) _mm256_cmp_pd((a), (b), _CMP_GT_OQ)
#include "_ridge_fit_impl.h"
#undef DG_SOURCE_FIT
#undef DG_FIT_ROW
#undef DG_VALUE
#undef DG_SIMD
#undef DG_TARGET
#undef DG_VECTOR
#undef DG_LANES
#undef DG_LOAD
#undef DG_STORE
#undef DG_SET
#undef DG_MUL
#undef DG_ADD
#undef DG_SUB
#undef DG_DIV
#undef DG_SQRT
#undef DG_ANDNOT
#undef DG_AND
#undef DG_MASK
#undef DG_LE
#undef DG_GT
#ifdef _MSC_VER
#pragma warning(pop)
#endif
#endif

static int
fit_row(const Py_buffer *views, Py_ssize_t count, double lower, double upper,
        double cap, double sigma, Py_ssize_t independent_samples,
        double *effective, double *output, FitWork *work)
{
    int contiguous = FLT_EVAL_METHOD == 0 && fegetround() == FE_TONEAREST;
    for (int i = 0; contiguous && i < 4; ++i)
        contiguous = views[i].strides[0] == (Py_ssize_t)sizeof(double) &&
                     (uintptr_t)views[i].buf % sizeof(double) == 0;
#if DG_HAVE_AVX2_TARGET
    if (contiguous && DG_AVX2_AVAILABLE())
        return fit_row_avx2(views, count, lower, upper, cap, sigma,
                            independent_samples, effective, output, work);
#endif
    if (contiguous)
        return fit_row_contiguous(views, count, lower, upper, cap, sigma,
                                  independent_samples, effective, output, work);
    return fit_row_strided(views, count, lower, upper, cap, sigma,
                          independent_samples, effective, output, work);
}

static PyObject *
fit_irls(PyObject *self, PyObject *args)
{
    RidgeModuleState *state = PyModule_GetState(self);
    ++state->scalar_calls;
    PyObject *objects[4];
    double lower, upper, cap, sigma, output[5];
    Py_ssize_t independent_samples;
    Py_buffer views[4] = {{0}};
    int acquired = 0;
    double *effective = NULL;
    PyObject *result = NULL;

    if (!PyArg_ParseTuple(args, "OOOOddddn", &objects[0], &objects[1],
                          &objects[2], &objects[3], &lower, &upper, &cap,
                          &sigma, &independent_samples)) return NULL;
    for (int i = 0; i < 4; ++i) {
        if (get_vector(objects[i], &views[i]) < 0) goto done;
        ++acquired;
    }
    Py_ssize_t count = views[0].shape[0];
    if (count == 0 || views[1].shape[0] != count || views[2].shape[0] != count ||
        views[3].shape[0] != count || !isfinite(lower) || !isfinite(upper) ||
        lower > upper || !isfinite(cap) || cap < 0.0 || !isfinite(sigma) ||
        sigma <= 0.0 || independent_samples < 1) {
        PyErr_SetString(PyExc_ValueError, "invalid robust ridge-fit inputs");
        goto done;
    }
    if ((size_t)count > SIZE_MAX / (6 * sizeof(double))) {
        PyErr_NoMemory();
        goto done;
    }
    effective = PyMem_Malloc((size_t)count * 6 * sizeof(double));
    if (effective == NULL) {
        PyErr_NoMemory();
        goto done;
    }
    int valid;
    FitWork work = {0};
    Py_BEGIN_ALLOW_THREADS
    valid = fit_row(views, count, lower, upper, cap, sigma, independent_samples,
                    effective, output, &work);
    Py_END_ALLOW_THREADS
    state->irls_iterations += work.iterations;
    if (valid) {
        ++state->scalar_successes;
        result = Py_BuildValue("(ddddd)", output[0], output[1], output[2], output[3], output[4]);
    }
    else {
        Py_INCREF(Py_None);
        result = Py_None;
    }

done:
    PyMem_Free(effective);
    for (int i = 0; i < acquired; ++i) PyBuffer_Release(&views[i]);
    return result;
}

static int
get_matrix(PyObject *object, Py_buffer *view, int writable)
{
    int flags = PyBUF_FORMAT | PyBUF_ND | PyBUF_STRIDES;
    if (writable) flags |= PyBUF_WRITABLE;
    if (PyObject_GetBuffer(object, view, flags) < 0) return -1;
    if (view->ndim != 2 || view->itemsize != (Py_ssize_t)sizeof(double) ||
        view->shape == NULL || view->strides == NULL || view->format == NULL ||
        strcmp(view->format, "d") != 0 || !PyBuffer_IsContiguous(view, 'C')) {
        PyBuffer_Release(view);
        view->obj = NULL;
        PyErr_SetString(PyExc_TypeError, "expected a contiguous native float64 matrix");
        return -1;
    }
    return 0;
}

/* Include the holes between strided elements. A conservative span is enough to
 * prove that writing a result cannot change a later row's input. */
static int
buffer_span(const Py_buffer *view, uintptr_t *begin, uintptr_t *end)
{
    uintptr_t low = (uintptr_t)view->buf, high = low;
    if (view->buf == NULL || view->itemsize <= 0) return 0;
    for (int axis = 0; axis < view->ndim; ++axis) {
        if (view->shape[axis] <= 0 ||
            (view->suboffsets != NULL && view->suboffsets[axis] >= 0)) return 0;
        Py_ssize_t stride = view->strides[axis];
        uintptr_t magnitude = stride >= 0 ? (uintptr_t)stride :
                              (uintptr_t)(-(stride + 1)) + 1;
        uintptr_t steps = (uintptr_t)(view->shape[axis] - 1);
        if (magnitude != 0 && steps > UINTPTR_MAX / magnitude) return 0;
        uintptr_t offset = steps * magnitude;
        if (stride < 0) {
            if (low < offset) return 0;
            low -= offset;
        } else {
            if (high > UINTPTR_MAX - offset) return 0;
            high += offset;
        }
    }
    if (high > UINTPTR_MAX - (uintptr_t)view->itemsize) return 0;
    *begin = low;
    *end = high + (uintptr_t)view->itemsize;
    return 1;
}

static PyObject *
fit_irls_batch(PyObject *self, PyObject *args)
{
    RidgeModuleState *state = PyModule_GetState(self);
    ++state->batch_calls;
    PyObject *objects[6];
    Py_buffer views[6] = {{0}};
    double lower, upper, sigma;
    Py_ssize_t independent_samples;
    int acquired = 0, valid = 1;
    double *scratch = NULL;
    PyObject *result = NULL;
    if (!PyArg_ParseTuple(args, "OOOOOdddnO", &objects[0], &objects[1], &objects[2],
                          &objects[3], &objects[4], &lower, &upper, &sigma,
                          &independent_samples, &objects[5])) return NULL;
    for (int i = 0; i < 6; ++i) {
        int status = (i < 2 || i == 5) ? get_matrix(objects[i], &views[i], i == 5) :
                                               get_vector(objects[i], &views[i]);
        if (status < 0) goto done;
        ++acquired;
    }
    Py_ssize_t rows = views[0].shape[0], count = views[0].shape[1];
    if (rows == 0 || count == 0 || views[1].shape[0] != rows || views[1].shape[1] != count ||
        views[2].shape[0] != count || views[3].shape[0] != count || views[4].shape[0] != rows ||
        views[5].shape[0] != rows || views[5].shape[1] != 5 ||
        !isfinite(lower) || !isfinite(upper) || lower > upper ||
        !isfinite(sigma) || sigma <= 0.0 || independent_samples < 1) {
        PyErr_SetString(PyExc_ValueError, "invalid robust ridge-fit batch inputs");
        goto done;
    }
    uintptr_t output_begin, output_end;
    if (!buffer_span(&views[5], &output_begin, &output_end)) {
        PyErr_SetString(PyExc_ValueError, "unsupported robust ridge-fit output buffer");
        goto done;
    }
    for (int i = 0; i < 5; ++i) {
        uintptr_t input_begin, input_end;
        if (!buffer_span(&views[i], &input_begin, &input_end) ||
            (output_begin < input_end && input_begin < output_end)) {
            PyErr_SetString(PyExc_ValueError, "robust ridge-fit output must not overlap inputs");
            goto done;
        }
    }
    if ((size_t)count > SIZE_MAX / (6 * sizeof(double))) {
        PyErr_NoMemory();
        goto done;
    }
    scratch = PyMem_Malloc((size_t)count * 6 * sizeof(double));
    if (scratch == NULL) {
        PyErr_NoMemory();
        goto done;
    }
    Py_buffer row_views[4] = {views[0], views[1], views[2], views[3]};
    row_views[0].strides = views[0].strides + 1;
    row_views[1].strides = views[1].strides + 1;
    state->batch_rows += (unsigned long long)rows;
    FitWork work = {0};
    Py_BEGIN_ALLOW_THREADS
    for (Py_ssize_t row = 0; row < rows; ++row) {
        double cap = at(&views[4], row), output[5];
        if (!isfinite(cap) || cap < 0.0) {
            valid = 0;
            break;
        }
        row_views[0].buf = (char *)views[0].buf + row * views[0].strides[0];
        row_views[1].buf = (char *)views[1].buf + row * views[1].strides[0];
        if (!fit_row(row_views, count, lower, upper, cap, sigma,
                     independent_samples, scratch, output, &work)) {
            valid = 0;
            break;
        }
        memcpy((char *)views[5].buf + row * views[5].strides[0], output, sizeof(output));
    }
    Py_END_ALLOW_THREADS
    state->irls_iterations += work.iterations;
    if (valid) state->batch_successful_rows += (unsigned long long)rows;
    result = PyBool_FromLong(valid);
done:
    PyMem_Free(scratch);
    for (int i = 0; i < acquired; ++i) PyBuffer_Release(&views[i]);
    return result;
}

static PyObject *
fit_acoustic_batch(PyObject *self, PyObject *args);

static int
compare_finite_doubles(const void *left, const void *right)
{
    double a = *(const double *)left, b = *(const double *)right;
    return (a > b) - (a < b);
}

static double
median_of_three(double a, double b, double c)
{
    if (a < b) {
        if (b < c) return b;
        return a < c ? c : a;
    }
    if (a < c) return a;
    return b < c ? c : b;
}

/* Select exactly the same middle values as sorting the finite row. Three-way
 * partitioning handles repeated observations in one pass. A logarithmic depth
 * budget bounds adversarial pivot sequences by sorting only the active range.
 * Rows containing signed zero retain qsort's original equal-key ordering. */
static double
finite_row_median(double *values, Py_ssize_t count, int has_zero)
{
    Py_ssize_t middle = count / 2;
    if (has_zero) {
        qsort(values, (size_t)count, sizeof(double), compare_finite_doubles);
        return count % 2 ? values[middle] : (values[middle-1] + values[middle]) / 2.0;
    }
    Py_ssize_t lower = 0, upper = count;
    unsigned int depth = 0;
    for (Py_ssize_t width = count; width > 1; width >>= 1) depth += 2;
    while (upper - lower > 16) {
        if (depth == 0) {
            qsort(values + lower, (size_t)(upper - lower), sizeof(double), compare_finite_doubles);
            lower = upper;  /* The active range is sorted; skip the small sort. */
            break;
        }
        --depth;
        double pivot = median_of_three(values[lower], values[lower + (upper-lower)/2], values[upper-1]);
        Py_ssize_t less = lower, scan = lower, greater = upper;
        while (scan < greater) {
            double value = values[scan];
            if (value < pivot) {
                values[scan++] = values[less];
                values[less++] = value;
            } else if (value > pivot) {
                values[scan] = values[--greater];
                values[greater] = value;
            } else {
                ++scan;
            }
        }
        if (middle < less) upper = less;
        else if (middle >= greater) lower = greater;
        else {
            lower = upper;  /* The selected value lies in the equal band. */
            break;
        }
    }
    /* At most sixteen values remain. This bounded insertion sort performs
     * comparisons/moves only; it cannot alter any floating-point value. */
    for (Py_ssize_t i = lower + 1; i < upper; ++i) {
        double value = values[i];
        Py_ssize_t j = i;
        while (j > lower && value < values[j-1]) {
            values[j] = values[j-1];
            --j;
        }
        values[j] = value;
    }
    double higher = values[middle];
    if (count % 2) return higher;
    double lower_middle = values[0];
    for (Py_ssize_t i = 1; i < middle; ++i)
        if (values[i] > lower_middle) lower_middle = values[i];
    /* Keep NumPy/the previous kernel's addition followed by division. */
    return (lower_middle + higher) / 2.0;
}

/* Packed columns shared with native_ridge_batch.py. All ordinary complete rows
 * use fit_row, the same arithmetic as the existing scalar and batch kernels.
 * Missing support is a distinct status and never becomes a residual rejection. */
#define ACOUSTIC_FIT_COLUMNS 14
#define ACOUSTIC_FIT_MAX_VALUES 262144

static PyObject *
fit_acoustic_batch(PyObject *self, PyObject *args)
{
    RidgeModuleState *state = PyModule_GetState(self);
    ++state->acoustic_batch_calls;
    PyObject *objects[5], *result = NULL;
    Py_buffer views[5] = {{0}};
    int acquired = 0, valid = 1;
    double lower, upper, sigma, fraction;
    Py_ssize_t independent_samples;
    double *scratch = NULL;
    if (!PyArg_ParseTuple(args, "OOOOddddnO", &objects[0], &objects[1], &objects[2],
                          &objects[3], &lower, &upper, &sigma, &fraction,
                          &independent_samples, &objects[4])) return NULL;
    for (int i = 0; i < 5; ++i) {
        int status = (i < 2 || i == 4) ? get_matrix(objects[i], &views[i], i == 4) :
                                               get_vector(objects[i], &views[i]);
        if (status < 0) goto done;
        ++acquired;
    }
    Py_ssize_t rows = views[0].shape[0], count = views[0].shape[1];
    if (rows < 1 || count < 10 || count > ACOUSTIC_FIT_MAX_VALUES / rows ||
        views[1].shape[0] != rows || views[1].shape[1] != count ||
        views[2].shape[0] != count || views[3].shape[0] != count ||
        views[4].shape[0] != rows || views[4].shape[1] != ACOUSTIC_FIT_COLUMNS ||
        !isfinite(lower) || !isfinite(upper) || lower <= 0.0 || lower > upper ||
        !isfinite(sigma) || sigma <= 0.0 || !isfinite(fraction) || fraction < 0.0 ||
        fraction > 0.1 || independent_samples < 1 || independent_samples > count) {
        PyErr_SetString(PyExc_ValueError, "unsupported packed acoustic-fit inputs");
        goto done;
    }
    uintptr_t output_begin, output_end;
    if (!buffer_span(&views[4], &output_begin, &output_end)) {
        PyErr_SetString(PyExc_ValueError, "unsupported packed acoustic-fit output buffer");
        goto done;
    }
    for (int i = 0; i < 4; ++i) {
        uintptr_t input_begin, input_end;
        if (!buffer_span(&views[i], &input_begin, &input_end) ||
            (output_begin < input_end && input_begin < output_end)) {
            PyErr_SetString(PyExc_ValueError, "packed acoustic-fit output must not overlap inputs");
            goto done;
        }
    }
    /* One normalized weight vector, two preprocessing vectors and fit_row's
     * six vectors. The explicit input cap bounds scratch below 18 MiB. */
    scratch = PyMem_Malloc((size_t)count * 9 * sizeof(double));
    if (scratch == NULL) {
        PyErr_NoMemory();
        goto done;
    }
    double *weight = scratch, *u = scratch + count, *median_values = scratch + 2 * count;
    double *effective = scratch + 3 * count;
    Py_buffer row_views[4] = {views[0], views[1], views[2], views[3]};
    Py_ssize_t contiguous_stride = sizeof(double);
    row_views[0].strides = views[0].strides + 1;
    row_views[1].buf = u;
    row_views[1].strides = &contiguous_stride;
    row_views[3].buf = weight;
    row_views[3].strides = &contiguous_stride;
    unsigned long long fitted_rows = 0, incomplete_rows = 0;
    FitWork work = {0};
    state->acoustic_batch_rows += (unsigned long long)rows;
    Py_BEGIN_ALLOW_THREADS
    for (Py_ssize_t j = 0; j < count; ++j) {
        weight[j] = at(&views[3], j);
        if (!dg_finite(weight[j]) || weight[j] <= 0.0 || !dg_finite(at(&views[2], j))) {
            valid = 0;
            break;
        }
    }
    double weight_sum = valid ? 0.0 + pairwise_sum(weight, count) : NAN;
    if (!dg_finite(weight_sum) || weight_sum <= 0.0) valid = 0;
    if (valid) {
        for (Py_ssize_t j = 0; j < count; ++j) {
            weight[j] = (weight[j] * (double)independent_samples) / weight_sum;
            if (!dg_finite(weight[j]) || weight[j] <= 0.0) {
                valid = 0;
                break;
            }
        }
    }
    for (Py_ssize_t row = 0; valid && row < rows; ++row) {
        const char *factor_row = (const char *)views[0].buf + row * views[0].strides[0];
        const char *emission_row = (const char *)views[1].buf + row * views[1].strides[0];
        double packed[ACOUSTIC_FIT_COLUMNS];
        for (int k = 0; k < ACOUSTIC_FIT_COLUMNS; ++k) packed[k] = NAN;
        packed[0] = -1.0;
        /* A nonfinite value at either endpoint is conclusive. The full
         * scan still checks the interior, all extrema and factor signs. */
        double last_factor, last_emission;
        memcpy(&last_factor, factor_row + (count - 1) * sizeof(double), sizeof(double));
        memcpy(&last_emission, emission_row + (count - 1) * sizeof(double), sizeof(double));
        int incomplete = !dg_finite(last_factor) || !dg_finite(last_emission);
        int positive = 1;
        double minimum = INFINITY, maximum = -INFINITY;
        for (Py_ssize_t j = 0; !incomplete && j < count; ++j) {
            double factor, emitted;
            memcpy(&factor, factor_row + j * sizeof(double), sizeof(double));
            memcpy(&emitted, emission_row + j * sizeof(double), sizeof(double));
            if (!dg_finite(factor) || !dg_finite(emitted)) {
                incomplete = 1;
                break;
            }
            if (factor <= 0.0) positive = 0;
            if (emitted < minimum) minimum = emitted;
            if (emitted > maximum) maximum = emitted;
        }
        if (incomplete) {
            packed[0] = 0.0;
            packed[1] = -INFINITY;
            packed[13] = 0.0;
            ++incomplete_rows;
        } else {
            /* Zero extrema can have layout-dependent signed-zero reductions.
             * Keep that unusual numeric case on the original implementation. */
            if (!positive || minimum == 0.0 || maximum == 0.0) {
                valid = 0;
                break;
            }
            double span = maximum - minimum;
            if (span < 1e-9) span = 1e-9;
            double reference = (minimum + maximum) / 2.0;
            if (!dg_finite(span) || !dg_finite(reference)) {
                valid = 0;
                break;
            }
            int zero_ratio = 0;
            for (Py_ssize_t j = 0; j < count; ++j) {
                double factor, emitted;
                memcpy(&factor, factor_row + j * sizeof(double), sizeof(double));
                memcpy(&emitted, emission_row + j * sizeof(double), sizeof(double));
                u[j] = (emitted - reference) / span;
                median_values[j] = at(&views[2], j) / factor;
                zero_ratio |= median_values[j] == 0.0;
                if (!dg_finite(u[j]) || !dg_finite(median_values[j])) {
                    valid = 0;
                    break;
                }
            }
            if (!valid) break;
            double median = finite_row_median(median_values, count, zero_ratio);
            double cap = clip(median, lower, upper) * fraction;
            if (!dg_finite(median) || !dg_finite(cap)) {
                valid = 0;
                break;
            }
            row_views[0].buf = (void *)factor_row;
            double numeric[5];
            if (!fit_row(row_views, count, lower, upper, cap, sigma, independent_samples,
                         effective, numeric, &work)) {
                valid = 0;
                break;
            }
            packed[0] = 1.0;
            packed[1] = numeric[0];
            packed[2] = numeric[1];
            packed[3] = numeric[2];
            packed[4] = numeric[2] / span;
            packed[5] = reference;
            packed[6] = span;
            packed[7] = cap;
            packed[8] = numeric[3];
            packed[9] = numeric[4];
            packed[10] = (double)count;
            packed[11] = (double)independent_samples;
            packed[12] = cap && fabs(numeric[2]) > 0.99 * cap ? 1.0 : 0.0;
            packed[13] = 1.0;
            if (!dg_finite(packed[4])) {
                valid = 0;
                break;
            }
            ++fitted_rows;
        }
        memcpy((char *)views[4].buf + row * views[4].strides[0], packed, sizeof(packed));
    }
    Py_END_ALLOW_THREADS
    state->irls_iterations += work.iterations;
    if (valid) {
        state->acoustic_fitted_rows += fitted_rows;
        state->acoustic_incomplete_rows += incomplete_rows;
    }
    result = PyBool_FromLong(valid);
done:
    PyMem_Free(scratch);
    for (int i = 0; i < acquired; ++i) PyBuffer_Release(&views[i]);
    return result;
}

static PyObject *
fit_statistics(PyObject *self, PyObject *unused)
{
    RidgeModuleState *state = PyModule_GetState(self);
    return Py_BuildValue("{sK,sK,sK,sK,sK,sK,sK,sK,sK,sK}",
                        "scalar_calls", state->scalar_calls,
                        "scalar_successes", state->scalar_successes,
                        "batch_calls", state->batch_calls,
                        "batch_rows", state->batch_rows,
                        "batch_successful_rows", state->batch_successful_rows,
                        "acoustic_batch_calls", state->acoustic_batch_calls,
                        "acoustic_batch_rows", state->acoustic_batch_rows,
                        "acoustic_fitted_rows", state->acoustic_fitted_rows,
                        "acoustic_incomplete_rows", state->acoustic_incomplete_rows,
                        "irls_iterations", state->irls_iterations);
}

/* Only ordinary string-keyed dictionaries enter the fast validator. A custom
 * key or container can execute Python during lookup and keeps the Python path. */
static int
plain_dictionary(PyObject *object)
{
    if (!PyDict_CheckExact(object)) return 0;
    Py_ssize_t position = 0;
    PyObject *key, *value;
    while (PyDict_Next(object, &position, &key, &value)) {
        if (!PyUnicode_CheckExact(key)) return 0;
    }
    return 1;
}

static PyObject *
sequence_item(PyObject *sequence, Py_ssize_t index)
{
    return PyList_CheckExact(sequence) ? PyList_GET_ITEM(sequence, index) :
                                       PyTuple_GET_ITEM(sequence, index);
}

/* Return 0 for valid evidence, a positive first-failure code, or -1 for
 * Python fallback. Both public native interfaces share the same interned keys
 * and exact-type guards. No evidence is cached or trusted because a fitter
 * produced it; every call checks its current values. */
static int
ridge_event_reason(RidgeModuleState *state, PyObject *diagnostics, PyObject *scores,
                   PyObject *frequencies, PyObject *events)
{
    if (!PyList_CheckExact(diagnostics) || !PyList_CheckExact(scores) ||
        !PyList_CheckExact(frequencies) ||
        !(PyList_CheckExact(events) || PyTuple_CheckExact(events))) return -1;
    Py_ssize_t count = PyList_GET_SIZE(diagnostics);
    Py_ssize_t event_count = PyList_CheckExact(events) ? PyList_GET_SIZE(events) :
                                                     PyTuple_GET_SIZE(events);
    if (PyList_GET_SIZE(scores) != count || PyList_GET_SIZE(frequencies) != count ||
        event_count != count) return -1;

    for (Py_ssize_t i = 0; i < count; ++i) {
        PyObject *diagnostic = PyList_GET_ITEM(diagnostics, i);
        PyObject *event = sequence_item(events, i);
        PyObject *score_object = PyList_GET_ITEM(scores, i);
        PyObject *frequency_object = PyList_GET_ITEM(frequencies, i);
        if (!plain_dictionary(diagnostic) || !plain_dictionary(event) ||
            !PyFloat_CheckExact(score_object) || !PyFloat_CheckExact(frequency_object)) {
            return -1;
        }
        double values[10];
        for (int j = 0; j < 10; ++j) {
            PyObject *value = PyDict_GetItem(diagnostic, state->validation_keys[j]);
            if (value == NULL || !PyFloat_CheckExact(value)) return -1;
            values[j] = PyFloat_AS_DOUBLE(value);
        }
        PyObject *samples = PyDict_GetItem(diagnostic, state->validation_keys[10]);
        PyObject *independent = PyDict_GetItem(diagnostic, state->validation_keys[11]);
        if (samples == NULL || independent == NULL ||
            !PyLong_CheckExact(samples) || !PyLong_CheckExact(independent)) return -1;
        Py_ssize_t sample_count = PyLong_AsSsize_t(samples);
        if (PyErr_Occurred()) { PyErr_Clear(); return -1; }
        Py_ssize_t independent_count = PyLong_AsSsize_t(independent);
        if (PyErr_Occurred()) { PyErr_Clear(); return -1; }
        PyObject *optimizer = PyDict_GetItem(diagnostic, state->validation_keys[12]);
        if (optimizer != NULL && !PyBool_Check(optimizer)) return -1;
        PyObject *bounds = PyDict_GetItem(event, state->validation_keys[13]);
        if (bounds == NULL || !(PyList_CheckExact(bounds) || PyTuple_CheckExact(bounds))) {
            return -1;
        }
        Py_ssize_t size = PyList_CheckExact(bounds) ? PyList_GET_SIZE(bounds) : PyTuple_GET_SIZE(bounds);
        if (size != 2) return -1;
        PyObject *low_object = sequence_item(bounds, 0), *high_object = sequence_item(bounds, 1);
        if (!PyFloat_CheckExact(low_object) || !PyFloat_CheckExact(high_object)) return -1;
        double low = PyFloat_AS_DOUBLE(low_object), high = PyFloat_AS_DOUBLE(high_object);
        double fraction = 0.02;
        PyObject *quality = PyDict_GetItem(event, state->validation_keys[14]);
        if (quality != NULL) {
            if (!plain_dictionary(quality)) return -1;
            PyObject *configured = PyDict_GetItem(quality, state->validation_keys[15]);
            if (configured != NULL) {
                if (!PyFloat_CheckExact(configured)) return -1;
                fraction = PyFloat_AS_DOUBLE(configured);
            }
        }
        double score = PyFloat_AS_DOUBLE(score_object), frequency = PyFloat_AS_DOUBLE(frequency_object);
        if (!isfinite(values[0]) || values[0] != 1.0) return 1;
        int finite = isfinite(score) && isfinite(frequency);
        for (int j = 1; j < 10; ++j) finite = finite && isfinite(values[j]);
        if (!finite) return 2;
        if (independent_count < 1 || independent_count > sample_count || sample_count < 10 ||
            values[6] <= 0.0 || values[7] < 0.0 || values[8] < 0.0 ||
            !(0.0 <= values[9] && values[9] <= 1.0) || values[2] <= 0.0 || values[1] > 0.0) {
            return 3;
        }
        if (optimizer == Py_False) return 4;
        if (score != values[1] || frequency != values[2]) return 5;
        if (!isfinite(low) || !isfinite(high) || !(0.0 < low && low <= high) ||
            !(low <= frequency && frequency <= high) || !isfinite(fraction) ||
            !(0.0 <= fraction && fraction <= 0.1)) return 6;
        double drift = values[3], cap = values[7];
        if (!(low * fraction <= cap && cap <= high * fraction) || fabs(drift) > cap) {
            return 7;
        }
        if (fabs(values[4] * values[6] - drift) > 1e-12 + 1e-12 * fabs(drift)) {
            return 8;
        }
    }
    return 0;
}

/* Diagnostic compatibility API: preserve first-failure codes and tuple events.
 * Score summation and association arithmetic remain in Python. */
static PyObject *
event_fit_reason(PyObject *self, PyObject *args)
{
    PyObject *diagnostics, *scores, *frequencies, *events;
    RidgeModuleState *state = PyModule_GetState(self);
    if (state == NULL) return NULL;
    if (!PyArg_ParseTuple(args, "OOOO", &diagnostics, &scores, &frequencies, &events)) {
        return NULL;
    }
    int reason = ridge_event_reason(state, diagnostics, scores, frequencies, events);
    if (reason < 0) Py_RETURN_NONE;
    return PyLong_FromLong(reason);
}

/* Positive-only upstream API. Invalid or noncanonical inputs retain Python's
 * original failure ordering, custom behavior, and unbounded-integer semantics.
 * Its outer event container remains an exact list, as on upstream main. */
static PyObject *
valid_ridge_events(PyObject *self, PyObject *args)
{
    PyObject *diagnostics, *scores, *frequencies, *events;
    RidgeModuleState *state = PyModule_GetState(self);
    if (state == NULL) return NULL;
    if (!PyArg_ParseTuple(args, "OOOO", &diagnostics, &scores, &frequencies, &events)) {
        return NULL;
    }
    if (!PyList_CheckExact(events)) Py_RETURN_FALSE;
    return PyBool_FromLong(ridge_event_reason(state, diagnostics, scores, frequencies, events) == 0);
}

/* Aggregate already validated fit rows. The runtime's builtin sum preserves
 * Python 3.11/3.14 summation exactly; all traversal and bound arithmetic is C. */
static PyObject *
aggregate_cached_trials(PyObject *self, PyObject *args)
{
    PyObject *score_object, *ceiling_object, *limit_object, *sum_function;
    Py_buffer scores = {0}, ceilings = {0}, limits = {0};
    PyObject *result = NULL, *terms = NULL, *total = NULL, *upper_object = NULL;
    Py_ssize_t evaluated = 0, rejected = 0, unknown = 0, bounded_rejections = 0;
    Py_ssize_t best_index = -1;
    double best_score = -INFINITY, maximum_upper = -INFINITY;
    if (!PyArg_ParseTuple(args, "OOOO", &score_object, &ceiling_object,
                          &limit_object, &sum_function)) return NULL;
    if (get_matrix(score_object, &scores, 0) < 0 ||
        get_matrix(ceiling_object, &ceilings, 0) < 0 ||
        get_vector(limit_object, &limits) < 0) goto done;
    Py_ssize_t groups = scores.shape[0], clocks = scores.shape[1];
    if (groups < 1 || clocks < 1 || groups > 4096 || clocks > 4096/groups ||
        ceilings.shape[0] != groups || ceilings.shape[1] != clocks ||
        limits.shape[0] != groups || !PyCallable_Check(sum_function)) {
        PyErr_SetString(PyExc_ValueError, "invalid cached ridge aggregation inputs");
        goto done;
    }
    for (Py_ssize_t group = 0; group < groups; ++group) {
        double limit = at(&limits, group);
        if (!isfinite(limit) || limit <= 0.0) {
            PyErr_SetString(PyExc_ValueError, "cached ridge limits must be finite and positive");
            goto done;
        }
    }
    for (Py_ssize_t clock = 0; clock < clocks; ++clock) {
        int supported = 1, residual_failure = 0;
        double upper = 0.0;
        for (Py_ssize_t group = 0; group < groups; ++group) {
            double score, ceiling;
            memcpy(&score, (char *)scores.buf + group*scores.strides[0] +
                   clock*scores.strides[1], sizeof(score));
            memcpy(&ceiling, (char *)ceilings.buf + group*ceilings.strides[0] +
                   clock*ceilings.strides[1], sizeof(ceiling));
            if (score == -INFINITY) supported = 0;
            else if (!isfinite(score) || score > 0.0) {
                PyErr_SetString(PyExc_ValueError, "invalid cached ridge score");
                goto done;
            }
            if (ceiling == -INFINITY) residual_failure = 1;
            else if (!isfinite(ceiling) || ceiling < 0.0 || ceiling > nextafter(1.0, INFINITY)) {
                PyErr_SetString(PyExc_ValueError, "invalid cached ridge contribution bound");
                goto done;
            }
            upper = nextafter(upper + (ceiling < 0.0 ? 0.0 : ceiling), INFINITY);
        }
        if (upper > (double)groups) upper = (double)groups;
        if (!supported) {
            ++unknown;
            if (residual_failure) ++bounded_rejections;
            else if (upper > maximum_upper) maximum_upper = upper;
            continue;
        }
        if (residual_failure) {
            ++rejected;
            continue;
        }
        ++evaluated;
        terms = PyTuple_New(groups);
        if (terms == NULL) goto done;
        for (Py_ssize_t group = 0; group < groups; ++group) {
            double score;
            memcpy(&score, (char *)scores.buf + group*scores.strides[0] +
                   clock*scores.strides[1], sizeof(score));
            PyObject *value = PyFloat_FromDouble(1.0 - (-score)/at(&limits, group));
            if (value == NULL) goto done;
            PyTuple_SET_ITEM(terms, group, value);
        }
        total = PyObject_CallOneArg(sum_function, terms);
        Py_CLEAR(terms);
        if (total == NULL) goto done;
        double value = PyFloat_AsDouble(total);
        Py_CLEAR(total);
        if (PyErr_Occurred()) goto done;
        if (value > best_score) {
            best_score = value;
            best_index = clock;
        }
    }
    upper_object = isfinite(maximum_upper) ? PyFloat_FromDouble(maximum_upper) : Py_NewRef(Py_None);
    if (upper_object == NULL) goto done;
    result = Py_BuildValue("(ndnnnnO)", best_index, best_score, evaluated, rejected,
                           unknown, bounded_rejections, upper_object);
done:
    Py_XDECREF(terms);
    Py_XDECREF(total);
    Py_XDECREF(upper_object);
    if (limits.obj != NULL) PyBuffer_Release(&limits);
    if (ceilings.obj != NULL) PyBuffer_Release(&ceilings);
    if (scores.obj != NULL) PyBuffer_Release(&scores);
    return result;
}

/* Gather the original clock values directly from each sorted per-event table.
 * A missing value declines to the ordinary solver; no clock is approximated. */
static PyObject *
gather_cached_trials(PyObject *self, PyObject *args)
{
    PyObject *tables, *starts_object, *limits_object, *sum_function;
    PyObject *score_memory = NULL, *ceiling_memory = NULL, *packed = NULL, *result = NULL;
    Py_buffer starts = {0}, limits = {0};
    Py_buffer *sources = NULL;
    double *scratch = NULL;
    Py_ssize_t groups = 0;
    if (!PyArg_ParseTuple(args, "OOOO", &tables, &starts_object, &limits_object, &sum_function)) return NULL;
    if (!PyList_CheckExact(tables)) {
        PyErr_SetString(PyExc_TypeError, "cached ridge tables must be a plain list");
        return NULL;
    }
    groups = PyList_GET_SIZE(tables);
    if (get_vector(starts_object, &starts) < 0 || get_vector(limits_object, &limits) < 0) goto done;
    Py_ssize_t clocks = starts.shape[0];
    if (groups < 1 || groups > 4096 || clocks < 1 || clocks > 4096/groups || limits.shape[0] != groups) {
        PyErr_SetString(PyExc_ValueError, "invalid cached ridge gather inputs");
        goto done;
    }
    sources = PyMem_Calloc((size_t)groups*3, sizeof(Py_buffer));
    scratch = PyMem_Malloc((size_t)groups*(size_t)clocks*2*sizeof(double));
    if (sources == NULL || scratch == NULL) { PyErr_NoMemory(); goto done; }
    for (Py_ssize_t group = 0; group < groups; ++group) {
        PyObject *table = PyList_GET_ITEM(tables, group);
        if (!PyTuple_CheckExact(table) || PyTuple_GET_SIZE(table) != 3) {
            PyErr_SetString(PyExc_TypeError, "cached ridge tables need clock, score and ceiling vectors");
            goto done;
        }
        for (int column = 0; column < 3; ++column) {
            if (get_vector(PyTuple_GET_ITEM(table, column), &sources[3*group+column]) < 0) goto done;
        }
        Py_ssize_t count = sources[3*group].shape[0];
        if (count < 1 || sources[3*group+1].shape[0] != count || sources[3*group+2].shape[0] != count) {
            PyErr_SetString(PyExc_ValueError, "cached ridge table lengths differ");
            goto done;
        }
    }
    for (Py_ssize_t clock = 0; clock < clocks; ++clock) {
        double target = at(&starts, clock);
        for (Py_ssize_t group = 0; group < groups; ++group) {
            Py_buffer *times = &sources[3*group];
            Py_ssize_t lo = 0, hi = times->shape[0];
            while (lo < hi) {
                Py_ssize_t middle = lo+(hi-lo)/2;
                if (at(times, middle) < target) lo = middle+1;
                else hi = middle;
            }
            if (lo == times->shape[0] || at(times, lo) != target) {
                result = Py_NewRef(Py_None);
                goto done;
            }
            scratch[group*clocks+clock] = at(&sources[3*group+1], lo);
            scratch[groups*clocks+group*clocks+clock] = at(&sources[3*group+2], lo);
        }
    }
    Py_ssize_t shape[2] = {groups, clocks};
    Py_ssize_t strides[2] = {clocks*(Py_ssize_t)sizeof(double), sizeof(double)};
    Py_buffer score_view = {0}, ceiling_view;
    score_view.buf = scratch;
    score_view.len = groups*clocks*(Py_ssize_t)sizeof(double);
    score_view.itemsize = sizeof(double);
    score_view.readonly = 1;
    score_view.ndim = 2;
    score_view.format = "d";
    score_view.shape = shape;
    score_view.strides = strides;
    ceiling_view = score_view;
    ceiling_view.buf = scratch+groups*clocks;
    score_memory = PyMemoryView_FromBuffer(&score_view);
    ceiling_memory = PyMemoryView_FromBuffer(&ceiling_view);
    if (score_memory == NULL || ceiling_memory == NULL) goto done;
    packed = PyTuple_Pack(4, score_memory, ceiling_memory, limits_object, sum_function);
    if (packed == NULL) goto done;
    result = aggregate_cached_trials(self, packed);
done:
    Py_XDECREF(packed);
    Py_XDECREF(score_memory);
    Py_XDECREF(ceiling_memory);
    PyMem_Free(scratch);
    if (sources != NULL) {
        for (Py_ssize_t i = 0; i < groups*3; ++i) {
            if (sources[i].obj != NULL) PyBuffer_Release(&sources[i]);
        }
    }
    PyMem_Free(sources);
    if (limits.obj != NULL) PyBuffer_Release(&limits);
    if (starts.obj != NULL) PyBuffer_Release(&starts);
    return result;
}

static PyObject *
fit_diagnostics(PyObject *self, PyObject *args)
{
    PyObject *objects[8], *result = NULL, *samples = NULL, *independent = NULL;
    Py_buffer views[8] = {{0}};
    Py_ssize_t sample_count, independent_count;
    RidgeModuleState *state = PyModule_GetState(self);
    if (state == NULL) return NULL;
    if (!PyArg_ParseTuple(args, "OOOOOOOOnn", &objects[0], &objects[1], &objects[2], &objects[3],
        &objects[4], &objects[5], &objects[6], &objects[7], &sample_count, &independent_count)) return NULL;
    for (int column = 0; column < 8; ++column) {
        if (get_vector(objects[column], &views[column]) < 0) goto done;
        if (column > 0 && views[column].shape[0] != views[0].shape[0]) {
            PyErr_SetString(PyExc_ValueError, "ridge diagnostic vector lengths differ");
            goto done;
        }
    }
    if (sample_count < 1 || independent_count < 1 || independent_count > sample_count) {
        PyErr_SetString(PyExc_ValueError, "invalid ridge diagnostic sample counts");
        goto done;
    }
    result = PyList_New(views[0].shape[0]);
    samples = PyLong_FromSsize_t(sample_count);
    independent = PyLong_FromSsize_t(independent_count);
    if (result == NULL || samples == NULL || independent == NULL) goto failed;
    static const int order[] = {1, 2, 3, 4, 5, 6, 7, 16, 8, 0, 10, 11, 9};
    for (Py_ssize_t row = 0; row < views[0].shape[0]; ++row) {
        double beta = at(&views[2], row), span = at(&views[5], row), cap = at(&views[7], row);
        double values[] = {1.0, at(&views[0], row), at(&views[1], row), beta,
            beta/span, at(&views[6], row), span, cap, at(&views[3], row), at(&views[4], row)};
        for (int field = 0; field < 10; ++field) {
            if (!isfinite(values[field])) {
                /* Let NumPy retain its configured warning/error behavior. */
                Py_CLEAR(result);
                result = Py_NewRef(Py_None);
                goto done;
            }
        }
        PyObject *diagnostic = PyDict_New();
        if (diagnostic == NULL) goto failed;
        for (int field = 0; field < 13; ++field) {
            int key = order[field];
            PyObject *value = (key < 10 ? PyFloat_FromDouble(values[key]) :
                key == 10 ? Py_NewRef(samples) : key == 11 ? Py_NewRef(independent) :
                PyBool_FromLong(cap != 0.0 && fabs(beta) > 0.99*cap));
            if (value == NULL || PyDict_SetItem(diagnostic, state->validation_keys[key], value) < 0) {
                Py_XDECREF(value);
                Py_DECREF(diagnostic);
                goto failed;
            }
            Py_DECREF(value);
        }
        PyList_SET_ITEM(result, row, diagnostic);
    }
    goto done;
failed:
    Py_CLEAR(result);
done:
    Py_XDECREF(samples);
    Py_XDECREF(independent);
    for (int column = 0; column < 8; ++column) {
        if (views[column].obj != NULL) PyBuffer_Release(&views[column]);
    }
    return result;
}

static PyMethodDef methods[] = {
    {"peak_local_prominence", peak_local_prominence, METH_VARARGS,
     "Compute recorded-peak prominence with NumPy-compatible median rounding."},
    {"fit_irls", fit_irls, METH_VARARGS, "Run six robust ridge-fit iterations in C."},
    {"event_fit_reason", event_fit_reason, METH_VARARGS, "Validate canonical per-event fit evidence, or request Python fallback."},
    {"fit_irls_batch", fit_irls_batch, METH_VARARGS,
     "Run the same robust fit for contiguous clock rows with shared scratch storage."},
    {"fit_acoustic_batch", fit_acoustic_batch, METH_VARARGS,
     "Preprocess acoustic rows and fit packed scalar-consistent ridge diagnostics."},
    {"fit_statistics", fit_statistics, METH_NOARGS, "Read native fit operation counters."},
    {"valid_ridge_events", valid_ridge_events, METH_VARARGS,
     "Recognize valid canonical ridge evidence; other inputs retain Python validation."},
    {"aggregate_cached_trials", aggregate_cached_trials, METH_VARARGS,
     "Reduce validated cached clock rows with exact runtime float summation."},
    {"gather_cached_trials", gather_cached_trials, METH_VARARGS,
     "Gather exact original clock rows and reduce them without Python traversal."},
    {"fit_diagnostics", fit_diagnostics, METH_VARARGS,
     "Materialize unchanged ridge diagnostic dictionaries from native float64 vectors."},
    {NULL, NULL, 0, NULL}
};

static int
ridge_traverse(PyObject *module, visitproc visit, void *arg)
{
    RidgeModuleState *state = PyModule_GetState(module);
    for (int i = 0; i < 17; ++i) Py_VISIT(state->validation_keys[i]);
    return 0;
}

static int
ridge_clear(PyObject *module)
{
    RidgeModuleState *state = PyModule_GetState(module);
    for (int i = 0; i < 17; ++i) Py_CLEAR(state->validation_keys[i]);
    return 0;
}

static void
ridge_free(void *module)
{
    ridge_clear((PyObject *)module);
}

static struct PyModuleDef module = {
    PyModuleDef_HEAD_INIT, "_native_ridge", NULL, sizeof(RidgeModuleState), methods,
    NULL, ridge_traverse, ridge_clear, ridge_free
};

PyMODINIT_FUNC
PyInit__native_ridge(void)
{
    PyObject *created = PyModule_Create(&module);
    if (created == NULL) return NULL;
    RidgeModuleState *state = PyModule_GetState(created);
    for (int i = 0; i < 17; ++i) {
        state->validation_keys[i] = PyUnicode_InternFromString(validation_names[i]);
        if (state->validation_keys[i] == NULL) {
            Py_DECREF(created);
            return NULL;
        }
    }
    return created;
}
