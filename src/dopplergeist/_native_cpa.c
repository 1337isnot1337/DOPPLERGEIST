/* Optional exact-order CPA neighbour reduction. No NumPy C headers.
 * Keep endpoint spline solving and row construction in Python. Either consume
 * its sorted neighbour list or test the radius directly in bounded blocks.
 */
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <fenv.h>
#include <math.h>
#include <stdint.h>
#include <string.h>

typedef struct { unsigned long long successful_calls; } module_state;

/* NumPy reduces the three coordinates in order. Do not reassociate or fuse
 * these additions and multiplications; setup.py disables both optimizations.
 */
static double sum3(double a, double b, double c) {
    return ((0.0 + a) + b) + c;
}

static double distance2(const double *position, const double *observer) {
    double x = position[0] - observer[0];
    double y = position[1] - observer[1];
    double z = position[2] - observer[2];
    return sum3(x*x, y*y, z*z);
}

static int project(const double *first, const double *last,
                   const double *observer, double *fraction, double *squared) {
    double delta[3], residual[3], projected[3];
    for (int j = 0; j < 3; ++j) {
        delta[j] = last[j] - first[j];
        residual[j] = first[j] - observer[j];
    }
    double length2 = sum3(delta[0]*delta[0], delta[1]*delta[1], delta[2]*delta[2]);
    double dot = sum3(residual[0]*delta[0], residual[1]*delta[1], residual[2]*delta[2]);
    double denominator = length2 < 1e-12 ? 1e-12 : length2;
    double f = -dot / denominator;
    if (!isfinite(length2) || !isfinite(dot) || !isfinite(f)) return 0;
    if (f < 0.0) f = 0.0;
    else if (f > 1.0) f = 1.0;
    for (int j = 0; j < 3; ++j)
        projected[j] = residual[j] + f*delta[j];
    *squared = sum3(projected[0]*projected[0], projected[1]*projected[1],
                    projected[2]*projected[2]);
    *fraction = f;
    return isfinite(*squared);
}

static int reduce_graph(const double *position, Py_ssize_t position_count,
                        const double *observers, Py_ssize_t observer_count,
                        const Py_ssize_t *counts, const Py_ssize_t *sample,
                        Py_ssize_t sample_count, Py_ssize_t *endpoints,
                        Py_ssize_t *indices, double *values, Py_ssize_t capacity,
                        Py_ssize_t *sizes) {
    Py_ssize_t base = 0;
    for (Py_ssize_t oi = 0; oi < observer_count; ++oi) {
        Py_ssize_t count = counts[oi];
        if (count < 0 || count > sample_count-base) return 0;
        const Py_ssize_t *samples = sample + base;
        const double *observer = observers + 3*oi;
        for (int j = 0; j < 3; ++j) if (!isfinite(observer[j])) return 0;
        for (Py_ssize_t j = 0; j < count; ++j)
            if (samples[j] < 0 || samples[j] >= position_count) return 0;
        base += count;
        if (!count) continue;
        double previous = distance2(position + 3*samples[0], observer);
        if (!isfinite(previous)) return 0;
        if (count == 1) continue;
        double current = distance2(position + 3*samples[1], observer);
        if (!isfinite(current)) return 0;
        if (samples[0] == 0 && samples[1] == 1 && previous <= current)
            endpoints[sizes[0]++] = oi;
        for (Py_ssize_t j = 1; j < count-1; ++j) {
            double following = distance2(position + 3*samples[j+1], observer);
            if (!isfinite(following)) return 0;
            Py_ssize_t k = samples[j];
            if (samples[j-1] == k-1 && samples[j+1] == k+1
                    && current <= previous && current < following) {
                double fraction[2], squared[2];
                if (!project(position + 3*(k-1), position + 3*k, observer,
                             fraction, squared)
                        || !project(position + 3*k, position + 3*(k+1), observer,
                                    fraction+1, squared+1)) return 0;
                /* np.argmin selects the first edge on an exact tie. */
                int edge = squared[1] < squared[0];
                Py_ssize_t out = sizes[2]++;
                if (out >= capacity) return 0;
                indices[out] = oi;
                indices[capacity+out] = edge ? k : k-1;
                values[out] = fraction[edge];
                values[capacity+out] = squared[edge];
            }
            previous = current;
            current = following;
        }
        if (samples[count-1] == position_count-1
                && samples[count-2] == position_count-2 && current <= previous)
            endpoints[observer_count+sizes[1]++] = oi;
    }
    return base == sample_count;
}

static int view_array(PyObject *object, Py_buffer *view, int integer, int writable) {
    int flags = PyBUF_FORMAT | PyBUF_ND | PyBUF_STRIDES;
    if (writable) flags |= PyBUF_WRITABLE;
    if (PyObject_GetBuffer(object, view, flags) < 0) return 0;
    size_t size = integer ? sizeof(Py_ssize_t) : sizeof(double);
    if (view->itemsize != (Py_ssize_t)size || !view->format
            || !PyBuffer_IsContiguous(view, 'C')
            || (uintptr_t)view->buf % size != 0) return 0;
    if (!integer) return strcmp(view->format, "d") == 0;
    return strlen(view->format) == 1 && strchr("nliq", view->format[0]) != NULL;
}

static int matrix_shape(const Py_buffer *view, Py_ssize_t rows, Py_ssize_t columns) {
    return view->ndim == 2 && view->shape[0] == rows && view->shape[1] == columns;
}

static int disjoint(const Py_buffer *a, const Py_buffer *b) {
    uintptr_t first = (uintptr_t)a->buf, second = (uintptr_t)b->buf;
    if (a->len < 0 || b->len < 0
            || (uintptr_t)a->len > UINTPTR_MAX-first
            || (uintptr_t)b->len > UINTPTR_MAX-second) return 0;
    return !a->len || !b->len || first+(uintptr_t)a->len <= second
        || second+(uintptr_t)b->len <= first;
}

static PyObject *select_edges(PyObject *self, PyObject *args) {
    PyObject *objects[7];
    Py_buffer views[7] = {{0}};
    Py_ssize_t sizes[3] = {0, 0, 0};
    int success = 0;
    if (!PyArg_ParseTuple(args, "OOOOOOO", &objects[0], &objects[1], &objects[2],
                          &objects[3], &objects[4], &objects[5], &objects[6])) return NULL;
    if (fegetround() != FE_TONEAREST) Py_RETURN_NONE;
    for (int i = 0; i < 7; ++i)
        if (!view_array(objects[i], views+i, i >= 2 && i <= 5, i >= 4)) goto done;
    for (int i = 4; i < 7; ++i)
        for (int j = 0; j < i; ++j)
            if (!disjoint(views+i, views+j)) goto done;
    if (views[0].ndim != 2 || views[0].shape[0] < 2 || views[0].shape[1] != 3
            || views[1].ndim != 2 || views[1].shape[1] != 3
            || views[2].ndim != 1 || views[2].shape[0] != views[1].shape[0]
            || views[3].ndim != 1
            || !matrix_shape(views+4, 2, views[1].shape[0])
            || !matrix_shape(views+5, 2, views[3].shape[0]/2)
            || !matrix_shape(views+6, 2, views[3].shape[0]/2)) goto done;
    /* Failed probes leave NumPy's warning/exception behavior to the reference
     * path. Do not leak the probe's floating-point flags into that fallback.
     */
    fenv_t previous_environment;
    if (fegetenv(&previous_environment) != 0) goto done;
    Py_BEGIN_ALLOW_THREADS
    if (feclearexcept(FE_ALL_EXCEPT) == 0) {
        success = reduce_graph(views[0].buf, views[0].shape[0], views[1].buf,
                               views[1].shape[0], views[2].buf, views[3].buf,
                               views[3].shape[0], views[4].buf, views[5].buf,
                               views[6].buf, views[3].shape[0]/2, sizes);
        if (fetestexcept(FE_INVALID | FE_DIVBYZERO | FE_OVERFLOW)) success = 0;
    }
    if (fesetenv(&previous_environment) != 0) success = 0;
    Py_END_ALLOW_THREADS
done:
    for (int i = 0; i < 7; ++i) if (views[i].obj) PyBuffer_Release(views+i);
    if (PyErr_Occurred()) PyErr_Clear();
    if (!success) Py_RETURN_NONE;
    ((module_state *)PyModule_GetState(self))->successful_calls++;
    return Py_BuildValue("nnn", sizes[0], sizes[1], sizes[2]);
}

static PyObject *successful_calls(PyObject *self, PyObject *unused) {
    return PyLong_FromUnsignedLongLong(((module_state *)PyModule_GetState(self))->successful_calls);
}

/* A sampled minimum only needs three consecutive members of the radius
 * graph. Walk the time lattice directly, reusing the exact projection code.
 * A missing sample breaks the run. Conservative block bounds save the
 * distance calculations for distant legs. If a point is close to the radius
 * boundary, defer the entire batch to the existing cKDTree implementation.
 * This keeps rounding of the spatial query out of the model calculations. */
#define DG_CPA_MAX_POINTS 1048576
#define DG_CPA_MAX_STEPS 16384
#define DG_CPA_BLOCK 32

typedef struct {
    double low[3], high[3];
} DGCPABlock;

static int stream_graph(const double *position, Py_ssize_t n,
                        const double *observers, Py_ssize_t count,
                        double radius, Py_ssize_t *endpoints,
                        Py_ssize_t *indices, double *values,
                        Py_ssize_t capacity, Py_ssize_t *sizes) {
    DGCPABlock box[DG_CPA_MAX_STEPS / DG_CPA_BLOCK];
    double padded = radius + 0.0001;
    double inside = (radius - 0.0001) * (radius - 0.0001);
    double outside = padded * padded;
    for (Py_ssize_t k = 0; k < n; ++k) {
        DGCPABlock *b = &box[k/DG_CPA_BLOCK];
        for (int j = 0; j < 3; ++j) {
            double value = position[3*k+j];
            if (!(value >= -1.e7 && value <= 1.e7)) return 0;
            if (!(k % DG_CPA_BLOCK) || value < b->low[j]) b->low[j] = value;
            if (!(k % DG_CPA_BLOCK) || value > b->high[j]) b->high[j] = value;
        }
    }
    for (Py_ssize_t k = 0; k < n; k += DG_CPA_BLOCK) {
        DGCPABlock *b = &box[k/DG_CPA_BLOCK];
        for (int j = 0; j < 3; ++j) {
            b->low[j] -= padded;
            b->high[j] += padded;
        }
    }
    for (Py_ssize_t oi = 0; oi < count; ++oi) {
        const double *obs = observers+3*oi;
        for (int j = 0; j < 3; ++j)
            if (!(obs[j] >= -1.e7 && obs[j] <= 1.e7)) return 0;
        double previous = 0., current = 0.;
        Py_ssize_t run = 0;
        for (Py_ssize_t first = 0; first < n; first += DG_CPA_BLOCK) {
            const DGCPABlock *b = &box[first/DG_CPA_BLOCK];
            if (obs[0]<b->low[0] || obs[0]>b->high[0]
             || obs[1]<b->low[1] || obs[1]>b->high[1]
             || obs[2]<b->low[2] || obs[2]>b->high[2]) {
                run=0;
                continue;
            }
            Py_ssize_t stop = first + DG_CPA_BLOCK;
            if (stop > n) stop = n;
            for (Py_ssize_t k = first; k < stop; ++k) {
                double following = distance2(position + 3*k, obs);
                if (following >= inside) {
                    if (following <= outside) return 0;
                    run = 0;
                    continue;
                }
                if (k==1 && run && current<=following)
                    endpoints[sizes[0]++] = oi;
                if (run>=2 && current<=previous && current<following) {
                    double fraction[2], squared[2];
                    if (!project(position+3*(k-2), position+3*(k-1), obs, fraction, squared)
                     || !project(position+3*(k-1), position+3*k, obs, fraction+1, squared+1))
                        return 0;
                    int edge = squared[1] < squared[0];
                    Py_ssize_t out = sizes[2]++;
                    if (out>=capacity) return 0;
                    indices[out]=oi;
                    indices[capacity+out] = k-2+edge;
                    values[out]=fraction[edge];
                    values[capacity+out]=squared[edge];
                }
                previous = current;
                current = following;
                ++run;
            }
        }
        if (run>=2 && current<=previous)
            endpoints[count+sizes[1]++] = oi;
    }
    return 1;
}

static PyObject *stream_edges(PyObject *self, PyObject *args) {
    PyObject *objects[5];
    Py_buffer views[5] = {{0}};
    Py_ssize_t sizes[3] = {0, 0, 0};
    double radius;
    int success = 0;
    if (!PyArg_ParseTuple(args,"OOdOOO",&objects[0],&objects[1],&radius,
                          &objects[2],&objects[3],&objects[4])) return NULL;
    if (fegetround() != FE_TONEAREST || !(radius>=1. && radius<=1.e6))
        Py_RETURN_NONE;
    for (int i = 0; i < 5; ++i)
        if (!view_array(objects[i], views+i, i==2 || i==3, i>=2)) goto done;
    for (int i = 2; i < 5; ++i)
        for (int j = 0; j < i; ++j)
            if (!disjoint(views+i,views+j)) goto done;
    if (views[0].ndim!=2 || views[1].ndim!=2
        || views[0].shape[1]!=3 || views[1].shape[1]!=3) goto done;
    Py_ssize_t n = views[0].shape[0], count = views[1].shape[0];
    if (n<2 || n>DG_CPA_MAX_STEPS || count<=0 || count>DG_CPA_MAX_POINTS/n) goto done;
    Py_ssize_t capacity = (n/2)*count;
    if (!matrix_shape(views+2, 2, count)
        || !matrix_shape(views+3, 2, capacity)
        || !matrix_shape(views+4, 2, capacity)) goto done;
    fenv_t previous_environment;
    if (fegetenv(&previous_environment)!=0) goto done;
    Py_BEGIN_ALLOW_THREADS
    if (feclearexcept(FE_ALL_EXCEPT)==0) {
        success = stream_graph(views[0].buf,n,views[1].buf,count,radius,
                views[2].buf,views[3].buf,views[4].buf,capacity,sizes);
        if (fetestexcept(FE_INVALID | FE_DIVBYZERO | FE_OVERFLOW)) success=0;
    }
    if (fesetenv(&previous_environment)!=0) success=0;
    Py_END_ALLOW_THREADS
done:
    for (int i=0;i<5;++i) if (views[i].obj) PyBuffer_Release(views+i);
    if (PyErr_Occurred()) PyErr_Clear();
    if (!success) Py_RETURN_NONE;
    ((module_state *)PyModule_GetState(self))->successful_calls++;
    return Py_BuildValue("nnn",sizes[0],sizes[1],sizes[2]);
}

/* Exact traversal for two unconstrained optional event choices, with each
 * receiver's rows stable in original CPA order. The original Python code
 * charges for sorted index slices and visits to the unmatched option, even
 * when it can skip an empty branch. Preserve the order of both cap checks. */
typedef struct {
    Py_ssize_t count, capacity, work;
    Py_ssize_t *pairs;
} DGAssignments;

static Py_ssize_t slice_cost(Py_ssize_t n) {
    Py_ssize_t result = 0;
    for (Py_ssize_t k = n; k; k >>= 1) result += n;
    return result;
}

static int append_choices(DGAssignments *a, Py_ssize_t left, Py_ssize_t right) {
    if (a->count >= a->capacity) return -2;
    a->work += (left>=0 && right>=0) ? 2 : 1;
    if (a->work > 20*a->capacity) return -1;
    a->pairs[2*a->count]=left;
    a->pairs[2*a->count+1]=right;
    ++a->count;
    return 0;
}

static int enumerate_pairs(const Py_ssize_t *ids, const double *times,
                           Py_ssize_t na, Py_ssize_t nb, Py_ssize_t n,
                           double lower, double upper, DGAssignments *a) {
    Py_ssize_t limit=20*a->capacity;
    a->work = n+na+nb;
    if (a->work>limit) return -1;
    for (Py_ssize_t i=0;i<na+nb;) {
        Py_ssize_t first=i++;
        Py_ssize_t stop=first<na ? na : na+nb;
        while (i<stop && ids[3*i]==ids[3*first]) ++i;
        a->work += slice_cost(i-first);
        if (a->work > limit) return -1;
    }
    /* Keep scanning bounded. Dense cross products go to the existing
     * bisect-based enumerator before ordinary branch costs become excessive. */
    Py_ssize_t checks=0;
    for (Py_ssize_t i=0,j=na; i<na || j<na+nb;) {
        Py_ssize_t point = (i<na && (j==na+nb || ids[3*i]<ids[3*j]))
            ? ids[3*i] : ids[3*j];
        Py_ssize_t first=i, second=j;
        while (i<na && ids[3*i]==point) ++i;
        while (j<na+nb && ids[3*j]==point) ++j;
        /* Bound the product before multiplying on 32-bit builds. */
        if (j > second && i - first > (1048576 - checks) / (j - second)) return 1;
        checks += (i - first) * (j - second);
        a->work += slice_cost(i-first);
        if (a->work>limit) return -1;
        for (Py_ssize_t l=first;l<i;++l) {
            if (++a->work>limit) return -1;
            double lo=lower>times[3*l+1] ? lower : times[3*l+1];
            double hi=upper<times[3*l+2] ? upper : times[3*l+2];
            if (second<j) {
                Py_ssize_t count=0;
                for (Py_ssize_t r=second;r<j;++r)
                    count+=(times[3*r+1]<=hi && times[3*r+2]>=lo);
                a->work+=slice_cost(count);
                if (a->work>limit) return -1;
                if (count) {
                    for (Py_ssize_t r=second;r<j;++r) {
                        if (!(times[3*r+1]<=hi && times[3*r+2]>=lo)) continue;
                        if (++a->work>limit) return -1;
                        if (ids[3*l+1]==ids[3*r+1] && times[3*l]==times[3*r]) continue;
                        int code=append_choices(a,l,r);
                        if (code) return code;
                    }
                }
                /* Unmatched second event after the selected first. */
                if (++a->work>limit) return -1;
            }
            int code=append_choices(a,l,-1);
            if (code) return code;
        }
        if (i>first && ++a->work>limit) return -1; /* skip first */
        if (second<j) {
            a->work+=slice_cost(j-second);
            if (a->work>limit) return -1;
            for (Py_ssize_t r=second;r<j;++r) {
                if (++a->work>limit) return -1;
                int code=append_choices(a,-1,r);
                if (code) return code;
            }
            if (++a->work>limit) return -1; /* skip second */
        }
    }
    return 0;
}

static PyObject *assign_pairs(PyObject *self, PyObject *args) {
    PyObject *objects[3];
    Py_buffer views[3] = {{0}};
    Py_ssize_t na,n;
    double lower,upper;
    int status=1;
    DGAssignments a={0};
    if (!PyArg_ParseTuple(args,"OOOnndd",&objects[0],&objects[1],&objects[2],
                          &na,&n,&lower,&upper)) return NULL;
    if (fegetround()!=FE_TONEAREST || !(lower<=upper) || na<0 || n<1
            || n>100000 || na>n) Py_RETURN_NONE;
    for (int i=0;i<3;++i)
        if (!view_array(objects[i],views+i,i!=1,i==2)) goto done;
    if (!disjoint(views,views+2) || !disjoint(views+1,views+2)
        || views[0].ndim!=2 || views[0].shape[1]!=3
        || views[0].shape[0]<na || views[0].shape[0]-na>n
        || !matrix_shape(views+1,views[0].shape[0],3)
        || views[2].ndim!=2 || views[2].shape[1]!=2
        || views[2].shape[0]<1 || views[2].shape[0]>200000) goto done;
    a.capacity=views[2].shape[0];
    a.pairs=views[2].buf;
    Py_BEGIN_ALLOW_THREADS
    status=enumerate_pairs(views[0].buf,views[1].buf,na,views[0].shape[0]-na,n,
                           lower,upper,&a);
    Py_END_ALLOW_THREADS
done:
    for (int i=0;i<3;++i) if (views[i].obj) PyBuffer_Release(views+i);
    if (PyErr_Occurred()) PyErr_Clear();
    if (status==1) Py_RETURN_NONE;
    if (status<0) return Py_BuildValue("in",status,a.work);
    return Py_BuildValue("nn",a.count,a.work);
}

static PyMethodDef methods[] = {
    {"assign", assign_pairs, METH_VARARGS, "Match the canonical two-event association clock."},
    {"stream", stream_edges, METH_VARARGS, "Reduce a bounded time lattice directly."},
    {"select", select_edges, METH_VARARGS, "Reduce a canonical sorted CPA neighbour graph."},
    {"successful_calls", successful_calls, METH_NOARGS, "Count successful native CPA reductions."},
    {NULL, NULL, 0, NULL}
};
static struct PyModuleDef module = {
    PyModuleDef_HEAD_INIT, "_native_cpa", NULL, sizeof(module_state), methods
};
PyMODINIT_FUNC PyInit__native_cpa(void) { return PyModule_Create(&module); }
