#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <math.h>
#include <stdint.h>
#include <string.h>

#include "_native_simd.h"

/* Private packed core evidence. Keep in step with native_ridge_batch.py. */
#define WIDTH 14
#define STATUS 0
#define SCORE 1
#define F0 2
#define DRIFT 3
#define DRIFT_RATE 4
#define REFERENCE 5
#define SPAN 6
#define CAP 7
#define RMSE 8
#define OUTLIER 9
#define SAMPLE_COUNT 10
#define INDEPENDENT_COUNT 11
#define DRIFT_AT_BOUND 12
#define SUPPORT 13
#define CAPSULE_NAME "dopplergeist.packed_trials.v1"
#define MAX_CELLS 4096

enum { ACTIVE = 0, PRUNED = 1, COMPLETE = 2 };
enum {
    REASON_PARTIAL = 0,
    REASON_INCOMPLETE = 1,
    REASON_NONFINITE = 2,
    REASON_INVALID = 3,
    REASON_OPTIMIZER = 4,
    REASON_INCONSISTENT = 5,
    REASON_FREQUENCY = 6,
    REASON_DRIFT = 7,
    REASON_DRIFT_RATE = 8,
    REASON_RESIDUAL = 9,
    REASON_REJECTED = 10
};

typedef struct {
    Py_ssize_t trials, events, next_event;
    Py_ssize_t rejected_count, floor_count;
    int association, have_floor, screened, finished;
    double floor;
    double *settings, *fits, *prefix, *upper;
    unsigned char *state, *reason;
} TrialState;

/* CPython 3.12's built-in sum over exact floats uses Neumaier summation.
 * Preserve its first 0 + value addition and finite-compensation finalization.
 * Runtime selection is also guarded by the Python wrapper. Do not replace
 * this with NumPy's pairwise reduction or a serial sum on newer runtimes.
 * Reference: python/cpython, branch 3.12, Python/bltinmodule.c, builtin_sum. */
typedef struct { double value, correction; } OrderedSum;

static void
ordered_sum_add(OrderedSum *sum, double x)
{
    double next = sum->value + x;
    if (fabs(sum->value) >= fabs(x))
        sum->correction += (sum->value - next) + x;
    else
        sum->correction += (x - next) + sum->value;
    sum->value = next;
}

static double
ordered_sum_finish(OrderedSum sum)
{
    if (sum.correction != 0.0 && isfinite(sum.correction))
        sum.value += sum.correction;
    return sum.value;
}

static int
get_array(PyObject *object, Py_buffer *view, int ndim, int kind)
{
    if (PyObject_GetBuffer(object, view, PyBUF_FORMAT | PyBUF_ND | PyBUF_STRIDES) < 0)
        return -1;
    int format = 0;
    if (view->format != NULL) {
        if (kind == 0) format = strcmp(view->format, "d") == 0;
        else if (kind == 1) format = strcmp(view->format, "?") == 0;
        else format = strcmp(view->format, "n") == 0 || strcmp(view->format, "l") == 0 ||
                      strcmp(view->format, "q") == 0;
    }
    Py_ssize_t itemsize = kind == 1 ? 1 : kind == 2 ? sizeof(Py_ssize_t) : sizeof(double);
    if (view->ndim != ndim || view->itemsize != itemsize || !format ||
        view->shape == NULL || view->strides == NULL || view->suboffsets != NULL ||
        !PyBuffer_IsContiguous(view, 'C') || ((uintptr_t)view->buf % itemsize) != 0) {
        PyBuffer_Release(view);
        view->obj = NULL;
        return 0;
    }
    return 1;
}

static void
free_state(TrialState *state)
{
    if (state == NULL) return;
    PyMem_Free(state->settings);
    PyMem_Free(state->fits);
    PyMem_Free(state->prefix);
    PyMem_Free(state->upper);
    PyMem_Free(state->state);
    PyMem_Free(state->reason);
    PyMem_Free(state);
}

static void
destroy_state(PyObject *capsule)
{
    TrialState *state = PyCapsule_GetPointer(capsule, CAPSULE_NAME);
    if (state != NULL) free_state(state);
    else PyErr_Clear();
}

static TrialState *
read_state(PyObject *capsule)
{
    if (!PyCapsule_IsValid(capsule, CAPSULE_NAME)) return NULL;
    return PyCapsule_GetPointer(capsule, CAPSULE_NAME);
}

static PyObject *
active_indices(TrialState *state)
{
    Py_ssize_t count = 0;
    for (Py_ssize_t i = 0; i < state->trials; ++i) count += state->state[i] == ACTIVE;
    PyObject *bytes = PyBytes_FromStringAndSize(NULL, count * sizeof(Py_ssize_t));
    if (bytes == NULL) return NULL;
    char *target = PyBytes_AS_STRING(bytes);
    Py_ssize_t at = 0;
    for (Py_ssize_t i = 0; i < state->trials; ++i) {
        if (state->state[i] == ACTIVE) {
            memcpy(target + at * sizeof(Py_ssize_t), &i, sizeof(i));
            ++at;
        }
    }
    return bytes;
}

static PyObject *
create(PyObject *self, PyObject *args)
{
    PyObject *settings_object, *result = NULL;
    Py_buffer view = {0};
    Py_ssize_t trials;
    int association, have_floor;
    double floor;
    if (!PyArg_ParseTuple(args, "Ondpp", &settings_object, &trials, &floor,
                          &association, &have_floor)) return NULL;
    int status = get_array(settings_object, &view, 2, 0);
    if (status < 0) return NULL;
    if (!status) Py_RETURN_NONE;
    Py_ssize_t events = view.shape[0];
    if (trials < 1 || trials > MAX_CELLS || events < 1 || events > MAX_CELLS / trials ||
        view.shape[1] != 4 || !isfinite(floor) || (have_floor && !association)) goto unsupported;
    const double *settings = view.buf;
    for (Py_ssize_t i = 0; i < events; ++i) {
        const double *event = settings + i * 4;
        if (!isfinite(event[0]) || !isfinite(event[1]) ||
            !(0.0 < event[0] && event[0] <= event[1]) || !isfinite(event[2]) ||
            !(0.0 <= event[2] && event[2] <= 0.1) || !isfinite(event[3]) || event[3] <= 0.0)
            goto unsupported;
    }
    TrialState *state = PyMem_Calloc(1, sizeof(*state));
    if (state == NULL) { PyErr_NoMemory(); goto done; }
    state->trials = trials;
    state->events = events;
    state->association = association;
    state->have_floor = have_floor;
    state->floor = floor;
    state->settings = PyMem_Malloc(events * 4 * sizeof(double));
    state->fits = PyMem_Calloc(events * trials * WIDTH, sizeof(double));
    state->prefix = PyMem_Calloc(trials, sizeof(double));
    state->upper = PyMem_Calloc(trials, sizeof(double));
    state->state = PyMem_Calloc(trials, 1);
    state->reason = PyMem_Calloc(trials, 1);
    if (state->settings == NULL || state->fits == NULL || state->prefix == NULL ||
        state->upper == NULL || state->state == NULL || state->reason == NULL) {
        free_state(state);
        PyErr_NoMemory();
        goto done;
    }
    memcpy(state->settings, settings, events * 4 * sizeof(double));
    result = PyCapsule_New(state, CAPSULE_NAME, destroy_state);
    if (result == NULL) free_state(state);
    goto done;
unsupported:
    result = Py_NewRef(Py_None);
done:
    PyBuffer_Release(&view);
    return result;
}

static PyObject *
screen(PyObject *self, PyObject *args)
{
    PyObject *capsule, *rejected_object, *upper_object, *result = NULL;
    Py_buffer rejected = {0}, upper = {0};
    if (!PyArg_ParseTuple(args, "OOO", &capsule, &rejected_object, &upper_object)) return NULL;
    TrialState *state = read_state(capsule);
    if (state == NULL || state->finished || state->screened || state->next_event >= state->events)
        Py_RETURN_NONE;
    if (rejected_object == Py_None && upper_object == Py_None) {
        state->screened = 1;
        return active_indices(state);
    }
    int first = get_array(rejected_object, &rejected, 1, 1);
    if (first < 0) return NULL;
    if (!first) Py_RETURN_NONE;
    int second = get_array(upper_object, &upper, 1, 0);
    if (second < 0) goto done;
    if (!second || rejected.shape[0] != state->trials || upper.shape[0] != state->trials)
        goto unsupported;
    const unsigned char *flags = rejected.buf;
    const double *ceilings = upper.buf;
    for (Py_ssize_t i = 0; i < state->trials; ++i) {
        if (state->state[i] != ACTIVE) continue;
        if (flags[i]) {
            state->state[i] = PRUNED;
            state->upper[i] = -INFINITY;
            ++state->rejected_count;
        } else if (dg_finite(ceilings[i])) {
            state->state[i] = PRUNED;
            state->upper[i] = ceilings[i];
            ++state->floor_count;
        }
    }
    state->screened = 1;
    result = active_indices(state);
    goto done;
unsupported:
    result = Py_NewRef(Py_None);
done:
    PyBuffer_Release(&rejected);
    if (upper.obj != NULL) PyBuffer_Release(&upper);
    return result;
}

/* The row materializer represents counts as Python ints and has no custom
 * optimizer flag or independently supplied score/frequency aliases. All other
 * first-failure tests follow search._ridge_trial_classification in order. */
static int
event_reason(const double *fit, const double *settings)
{
    if (!dg_finite(fit[SUPPORT]) || fit[SUPPORT] != 1.0) return REASON_INCOMPLETE;
    for (int j = SCORE; j <= OUTLIER; ++j)
        if (!dg_finite(fit[j])) return REASON_NONFINITE;
    if (fit[INDEPENDENT_COUNT] < 1 || fit[INDEPENDENT_COUNT] > fit[SAMPLE_COUNT] ||
        fit[SAMPLE_COUNT] < 10 || fit[SPAN] <= 0.0 || fit[CAP] < 0.0 || fit[RMSE] < 0.0 ||
        !(0.0 <= fit[OUTLIER] && fit[OUTLIER] <= 1.0) || fit[F0] <= 0.0 || fit[SCORE] > 0.0)
        return REASON_INVALID;
    double low = settings[0], high = settings[1], fraction = settings[2];
    if (!(low <= fit[F0] && fit[F0] <= high)) return REASON_FREQUENCY;
    if (!(low * fraction <= fit[CAP] && fit[CAP] <= high * fraction) || fabs(fit[DRIFT]) > fit[CAP])
        return REASON_DRIFT;
    if (fabs(fit[DRIFT_RATE] * fit[SPAN] - fit[DRIFT]) > 1e-12 + 1e-12 * fabs(fit[DRIFT]))
        return REASON_DRIFT_RATE;
    return 0;
}

static double
event_ceiling(const double *fit, const double *settings)
{
    if (event_reason(fit, settings)) return 1.0;
    double loss = -fit[SCORE], limit = settings[3];
    if (loss > limit) return -INFINITY;
    return nextafter(1.0 - loss / limit, INFINITY);
}

static int
packed_row_supported(const double *fit)
{
    if (fit[STATUS] == 0.0)
        return fit[SCORE] == -INFINITY && isnan(fit[F0]) && fit[SUPPORT] == 0.0;
    if (fit[STATUS] != 1.0 || !(fit[DRIFT_AT_BOUND] == 0.0 || fit[DRIFT_AT_BOUND] == 1.0)) return 0;
    for (int j = SAMPLE_COUNT; j <= INDEPENDENT_COUNT; ++j) {
        if (!dg_finite(fit[j]) || fabs(fit[j]) > 9007199254740991.0 || trunc(fit[j]) != fit[j])
            return 0;
    }
    return 1;
}

static PyObject *
advance(PyObject *self, PyObject *args)
{
    PyObject *capsule, *indices_object, *fits_object, *result = NULL;
    Py_ssize_t event_index;
    Py_buffer indices = {0}, fits = {0};
    if (!PyArg_ParseTuple(args, "OnOO", &capsule, &event_index, &indices_object, &fits_object)) return NULL;
    TrialState *state = read_state(capsule);
    if (state == NULL || state->finished || event_index != state->next_event ||
        event_index >= state->events) Py_RETURN_NONE;
    int first = get_array(indices_object, &indices, 1, 2);
    if (first < 0) return NULL;
    if (!first) Py_RETURN_NONE;
    int second = get_array(fits_object, &fits, 2, 0);
    if (second < 0) goto done;
    if (!second || fits.shape[0] != indices.shape[0] || fits.shape[1] != WIDTH) goto unsupported;
    Py_ssize_t count = indices.shape[0], active = 0, previous = -1;
    const Py_ssize_t *rows = indices.buf;
    const double *values = fits.buf;
    for (Py_ssize_t i = 0; i < state->trials; ++i) active += state->state[i] == ACTIVE;
    if (count != active) goto unsupported;
    /* Validate every index/schema before changing state. A failed attempt can
     * then be discarded and replayed through the original Python traversal. */
    for (Py_ssize_t i = 0; i < count; ++i) {
        Py_ssize_t row = rows[i];
        if (row <= previous || row >= state->trials || state->state[row] != ACTIVE ||
            !packed_row_supported(values + i * WIDTH)) goto unsupported;
        previous = row;
    }
    const double *settings = state->settings + event_index * 4;
    Py_ssize_t remaining = state->events - event_index - 1;
    for (Py_ssize_t i = 0; i < count; ++i) {
        Py_ssize_t row = rows[i];
        const double *fit = values + i * WIDTH;
        memcpy(state->fits + (event_index * state->trials + row) * WIDTH, fit, WIDTH * sizeof(double));
        int reason = event_reason(fit, settings);
        if (state->reason[row] == 0) state->reason[row] = (unsigned char)reason;
        if (!remaining) {
            state->state[row] = COMPLETE;
            continue;
        }
        if (state->have_floor) {
            double contribution = event_ceiling(fit, settings);
            if (contribution == -INFINITY) {
                state->state[row] = PRUNED;
                state->upper[row] = -INFINITY;
                continue;
            }
            state->prefix[row] = nextafter(state->prefix[row] + contribution, INFINITY);
            double bound = state->prefix[row];
            for (Py_ssize_t j = 0; j < remaining; ++j) bound = nextafter(bound + 1.0, INFINITY);
            /* Python min(maximum, NaN) keeps maximum; fmin agrees. */
            bound = fmin((double)state->events, bound);
            if (bound < state->floor) {
                state->state[row] = PRUNED;
                state->upper[row] = bound;
            }
        }
    }
    ++state->next_event;
    state->screened = 0;
    result = active_indices(state);
    goto done;
unsupported:
    result = Py_NewRef(Py_None);
done:
    PyBuffer_Release(&indices);
    if (fits.obj != NULL) PyBuffer_Release(&fits);
    return result;
}

static double
trial_bound(TrialState *state, Py_ssize_t row)
{
    double upper = 0.0;
    for (Py_ssize_t i = 0; i < state->events; ++i) {
        const double *fit = state->fits + (i * state->trials + row) * WIDTH;
        double contribution = event_ceiling(fit, state->settings + i * 4);
        if (contribution == -INFINITY) return -INFINITY;
        upper = nextafter(upper + contribution, INFINITY);
    }
    return fmin((double)state->events, upper);
}

static PyObject *
summarize(PyObject *self, PyObject *capsule)
{
    TrialState *state = read_state(capsule);
    if (state == NULL || state->finished) Py_RETURN_NONE;
    for (Py_ssize_t row = 0; row < state->trials; ++row)
        if (state->state[row] == ACTIVE) Py_RETURN_NONE;
    Py_ssize_t evaluated = 0, rejected = 0, unknown = 0, partial = 0;
    Py_ssize_t bounded = 0, bounded_rejections = 0, best = -1;
    unsigned long long reasons = 0;
    double best_score = -INFINITY, best_residual = -INFINITY, maximum = -INFINITY;
    for (Py_ssize_t row = 0; row < state->trials; ++row) {
        double upper = NAN;
        if (state->state[row] == PRUNED) {
            ++partial;
            ++unknown;
            upper = state->upper[row];
            reasons |= 1ULL << REASON_PARTIAL;
        } else {
            OrderedSum residual_sum = {0.0, 0.0}, score_sum = {0.0, 0.0};
            int supported = 1;
            for (Py_ssize_t i = 0; i < state->events; ++i) {
                const double *fit = state->fits + (i * state->trials + row) * WIDTH;
                double score = fit[SCORE], loss = -score, limit = state->settings[i * 4 + 3];
                ordered_sum_add(&residual_sum, score);
                if (!dg_finite(loss) || loss > limit) supported = 0;
                if (dg_finite(loss) && loss <= limit)
                    ordered_sum_add(&score_sum, 1.0 - loss / limit);
            }
            double residual = ordered_sum_finish(residual_sum);
            double score = state->association ? (supported ? ordered_sum_finish(score_sum) : -INFINITY) : residual;
            int reason = state->reason[row];
            if (!reason && !dg_finite(residual)) reason = REASON_RESIDUAL;
            if (reason) {
                ++unknown;
                reasons |= 1ULL << reason;
                if (state->association) upper = trial_bound(state, row);
            } else if (state->association && !supported) {
                ++rejected;
                reasons |= 1ULL << REASON_REJECTED;
            } else {
                ++evaluated;
            }
            if (score > best_score) {
                best = row;
                best_score = score;
                best_residual = residual;
            }
        }
        if (!isnan(upper)) {
            ++bounded;
            if (upper == -INFINITY) ++bounded_rejections;
            else if (dg_finite(upper) && upper > maximum) maximum = upper;
        }
    }
    PyObject *best_rows = NULL, *pruned_bounds = NULL, *upper_object = NULL, *result = NULL;
    if (best >= 0) {
        best_rows = PyBytes_FromStringAndSize(NULL, state->events * WIDTH * sizeof(double));
        if (best_rows == NULL) goto done;
        char *target = PyBytes_AS_STRING(best_rows);
        for (Py_ssize_t i = 0; i < state->events; ++i)
            memcpy(target + i * WIDTH * sizeof(double),
                   state->fits + (i * state->trials + best) * WIDTH, WIDTH * sizeof(double));
    } else best_rows = Py_NewRef(Py_None);
    if (partial == state->trials) {
        pruned_bounds = PyBytes_FromStringAndSize((const char *)state->upper, state->trials * sizeof(double));
        if (pruned_bounds == NULL) goto done;
    } else pruned_bounds = Py_NewRef(Py_None);
    upper_object = isfinite(maximum) ? PyFloat_FromDouble(maximum) : Py_NewRef(Py_None);
    if (upper_object == NULL) goto done;
    result = Py_BuildValue(
        "{s:n,s:d,s:d,s:O,s:n,s:n,s:n,s:K,s:n,s:n,s:O,s:n,s:n,s:n,s:n,s:O}",
        "best_trial", best, "best_score", best_score, "best_residual", best_residual,
        "best_rows", best_rows, "evaluated_trials", evaluated, "rejected_trials", rejected,
        "unknown_trials", unknown, "reason_mask", reasons, "bounded_unknown_trials", bounded,
        "bounded_unknown_rejections", bounded_rejections, "unknown_score_upper_bound", upper_object,
        "partial_prunes", partial, "rejected_count", state->rejected_count,
        "floor_count", state->floor_count, "processed_events", state->next_event,
        "pruned_bounds", pruned_bounds);
    if (result != NULL) state->finished = 1;
done:
    Py_XDECREF(best_rows);
    Py_XDECREF(pruned_bounds);
    Py_XDECREF(upper_object);
    return result;
}

static PyMethodDef methods[] = {
    {"create", create, METH_VARARGS, "Create private bounded packed-trial state, or return None."},
    {"screen", screen, METH_VARARGS, "Apply existing full-grid dual decisions and return active indices."},
    {"advance", advance, METH_VARARGS, "Consume one event's packed fits and apply exact prefix bounds."},
    {"summarize", summarize, METH_O, "Aggregate completed trials without per-clock Python dictionaries."},
    {NULL, NULL, 0, NULL}
};

static struct PyModuleDef module = {PyModuleDef_HEAD_INIT, "_native_trials", NULL, -1, methods};

PyMODINIT_FUNC
PyInit__native_trials(void)
{
    return PyModule_Create(&module);
}
