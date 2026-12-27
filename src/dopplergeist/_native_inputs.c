#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <string.h>

enum {
    KEY_MEASUREMENT, KEY_EVENT, KEY_ARRAYS, KEY_SHAPES, KEY_STRIDES, KEY_BASES,
    KEY_BOUNDS, KEY_BOUND_VALUES, KEY_QUALITY, KEY_SETTINGS, KEY_TIME,
    KEY_F0_RANGE, KEY_BASE, KEY_GETATTRIBUTE, KEY_GETATTR, KEY_COUNT
};

typedef struct {
    /* Bounded module metadata only; no array or validation result is retained. */
    PyObject *keys[KEY_COUNT];
} InputModuleState;

static const char *key_names[KEY_COUNT] = {
    "measurement", "event", "arrays", "shapes", "strides", "bases",
    "bounds", "bound_values", "quality", "settings", "time",
    "f0_range_hz", "base", "__getattribute__", "__getattr__"
};

static int
plain_dict(PyObject *value)
{
    if (value == NULL || !PyDict_CheckExact(value)) return 0;
    Py_ssize_t position = 0;
    PyObject *key, *item;
    while (PyDict_Next(value, &position, &key, &item))
        if (!PyUnicode_CheckExact(key)) return 0;
    return 1;
}

static PyObject *
plain_instance_dict(PyObject *value, PyObject *expected_type,
                    InputModuleState *state, const int *fields, int field_count)
{
    if (!PyType_Check(expected_type) || Py_TYPE(expected_type) != &PyType_Type ||
        Py_TYPE(value) != (PyTypeObject *)expected_type) return NULL;
    PyTypeObject *type = (PyTypeObject *)expected_type;
    if (type->tp_base != &PyBaseObject_Type ||
        type->tp_getattro != PyObject_GenericGetAttr || !plain_dict(type->tp_dict) ||
        PyDict_GetItem(type->tp_dict, state->keys[KEY_GETATTRIBUTE]) != NULL ||
        PyDict_GetItem(type->tp_dict, state->keys[KEY_GETATTR]) != NULL) return NULL;
    /* Instance-dictionary lookup is equivalent to ordinary attribute lookup
     * only while no class descriptor can override any inspected field. */
    for (int i = 0; i < field_count; ++i)
        if (PyDict_GetItem(type->tp_dict, state->keys[fields[i]]) != NULL) return NULL;
    PyObject *dictionary = PyObject_GenericGetDict(value, NULL);
    if (dictionary == NULL) { PyErr_Clear(); return NULL; }
    if (!plain_dict(dictionary)) { Py_DECREF(dictionary); return NULL; }
    return dictionary;
}

static PyObject *
prepared_current(PyObject *self, PyObject *args)
{
    PyObject *owner, *measurement, *event, *prepared_type;
    PyObject *array_type, *setting_keys, *missing;
    if (!PyArg_ParseTuple(args, "OOOOOOO", &owner, &measurement, &event,
                         &prepared_type, &array_type, &setting_keys,
                         &missing)) return NULL;
    if (!PyType_Check(array_type) ||
        !(((PyTypeObject *)array_type)->tp_flags & Py_TPFLAGS_IMMUTABLETYPE) ||
        strcmp(((PyTypeObject *)array_type)->tp_name, "numpy.ndarray") != 0 ||
        !PyTuple_CheckExact(setting_keys) || PyTuple_GET_SIZE(setting_keys) != 4)
        Py_RETURN_NONE;
    for (int i = 0; i < 4; ++i)
        if (!PyUnicode_CheckExact(PyTuple_GET_ITEM(setting_keys, i))) Py_RETURN_NONE;
    InputModuleState *state = PyModule_GetState(self);
    const int fields[] = {KEY_MEASUREMENT, KEY_EVENT, KEY_ARRAYS, KEY_SHAPES,
                          KEY_STRIDES, KEY_BASES, KEY_BOUNDS, KEY_BOUND_VALUES,
                          KEY_QUALITY, KEY_SETTINGS};
    PyObject *dictionary = plain_instance_dict(owner, prepared_type, state, fields, 10);
    PyObject *spec_dictionary = NULL, *base = NULL;
    PyObject *result = NULL, *values[10];
    Py_buffer view = {0};
    if (dictionary == NULL) Py_RETURN_NONE;
    for (int i = 0; i < 10; ++i) {
        values[i] = PyDict_GetItem(dictionary, state->keys[fields[i]]);
        if (values[i] == NULL) goto unsupported;
    }
    if (measurement != values[0] || event != values[1]) goto not_current;
    PyObject *arrays = values[2], *shapes = values[3], *strides = values[4];
    PyObject *bases = values[5], *bounds = values[6], *bound_values = values[7];
    PyObject *quality = values[8], *settings = values[9];
    if (!PyTuple_CheckExact(measurement) || PyTuple_GET_SIZE(measurement) != 4 ||
        !plain_dict(event) || !plain_dict(quality) ||
        !PyTuple_CheckExact(arrays) || PyTuple_GET_SIZE(arrays) != 3 ||
        !PyTuple_CheckExact(shapes) || PyTuple_GET_SIZE(shapes) != 3 ||
        !PyTuple_CheckExact(strides) || PyTuple_GET_SIZE(strides) != 3 ||
        !PyTuple_CheckExact(bases) || PyTuple_GET_SIZE(bases) != 3 ||
        !PyTuple_CheckExact(bound_values) || PyTuple_GET_SIZE(bound_values) != 2 ||
        !PyTuple_CheckExact(settings) || PyTuple_GET_SIZE(settings) != 4 ||
        (!PyList_CheckExact(bounds) && !PyTuple_CheckExact(bounds))) goto unsupported;
    const int spec_fields[] = {KEY_TIME};
    PyObject *spec_type = (PyObject *)Py_TYPE(PyTuple_GET_ITEM(measurement, 0));
    spec_dictionary = plain_instance_dict(PyTuple_GET_ITEM(measurement, 0), spec_type,
                                          state, spec_fields, 1);
    if (spec_dictionary == NULL) goto unsupported;
    PyObject *time = PyDict_GetItem(spec_dictionary, state->keys[KEY_TIME]);
    if (time == NULL) goto unsupported;
    if (time != PyTuple_GET_ITEM(arrays, 0)) goto not_current;
    PyObject *event_quality = PyDict_GetItem(event, state->keys[KEY_QUALITY]);
    PyObject *event_bounds = PyDict_GetItem(event, state->keys[KEY_F0_RANGE]);
    if (event_quality == NULL) event_quality = Py_None;
    if (event_bounds == NULL) event_bounds = Py_None;
    if (event_quality != quality || event_bounds != bounds) goto not_current;
    int bounds_list = PyList_CheckExact(bounds);
    Py_ssize_t bounds_count = bounds_list ? PyList_GET_SIZE(bounds) : PyTuple_GET_SIZE(bounds);
    if (bounds_count != 2) goto not_current;
    for (int i = 0; i < 2; ++i) {
        PyObject *value = bounds_list ? PyList_GET_ITEM(bounds, i) : PyTuple_GET_ITEM(bounds, i);
        if (value != PyTuple_GET_ITEM(bound_values, i)) goto not_current;
    }
    for (int i = 0; i < 4; ++i) {
        PyObject *value = PyDict_GetItem(quality, PyTuple_GET_ITEM(setting_keys, i));
        if (value == NULL) value = missing;
        if (value != PyTuple_GET_ITEM(settings, i)) goto not_current;
    }
    for (int i = 0; i < 3; ++i) {
        PyObject *array = PyTuple_GET_ITEM(arrays, i);
        PyObject *shape = PyTuple_GET_ITEM(shapes, i);
        PyObject *stride = PyTuple_GET_ITEM(strides, i);
        if (Py_TYPE(array) != (PyTypeObject *)array_type ||
            !PyTuple_CheckExact(shape) || PyTuple_GET_SIZE(shape) != 1 ||
            !PyTuple_CheckExact(stride) || PyTuple_GET_SIZE(stride) != 1 ||
            !PyLong_CheckExact(PyTuple_GET_ITEM(shape, 0)) ||
            !PyLong_CheckExact(PyTuple_GET_ITEM(stride, 0))) goto unsupported;
        Py_ssize_t expected_shape = PyLong_AsSsize_t(PyTuple_GET_ITEM(shape, 0));
        if (expected_shape == -1 && PyErr_Occurred()) { PyErr_Clear(); goto unsupported; }
        Py_ssize_t expected_stride = PyLong_AsSsize_t(PyTuple_GET_ITEM(stride, 0));
        if (expected_stride == -1 && PyErr_Occurred()) { PyErr_Clear(); goto unsupported; }
        if (PyObject_GetBuffer(array, &view, PyBUF_FORMAT | PyBUF_ND | PyBUF_STRIDES) < 0) {
            PyErr_Clear(); goto unsupported;
        }
        /* Empty/singleton buffer exports may normalize strides. Their original
         * Python metadata checks remain authoritative. No NumPy struct layout
         * or dtype ABI is used here, and the data itself is never read. */
        if (view.ndim != 1 || view.shape == NULL || view.shape[0] <= 1 ||
            view.strides == NULL || view.suboffsets != NULL ||
            view.itemsize != sizeof(double) || view.format == NULL ||
            strcmp(view.format, "d") != 0) goto unsupported;
        if (view.shape[0] != expected_shape || view.strides[0] != expected_stride)
            goto not_current;
        base = PyObject_GetAttr(array, state->keys[KEY_BASE]);
        if (base == NULL) { PyErr_Clear(); goto unsupported; }
        if (base != PyTuple_GET_ITEM(bases, i) || !view.readonly) goto not_current;
        Py_CLEAR(base);
        PyBuffer_Release(&view);
        view.obj = NULL;
    }
    result = Py_NewRef(Py_True);
    goto done;
not_current:
    result = Py_NewRef(Py_False);
    goto done;
unsupported:
    result = Py_NewRef(Py_None);
done:
    if (view.obj != NULL) PyBuffer_Release(&view);
    Py_XDECREF(base);
    Py_XDECREF(spec_dictionary);
    Py_DECREF(dictionary);
    return result;
}

/* Copy only the same exact builtin containers/scalars as scoring_inputs.
 * The supplied, identity-checked sys.getsizeof keeps the existing byte charge.
 * No user copying, reduction, iteration or attribute hooks are invoked. */
static PyObject *
copy_value(PyObject *value, Py_ssize_t *remaining, PyTypeObject *numpy_float,
           PyObject *sizeof_function, unsigned int depth, int *supported)
{
    if (depth > 64) { *supported = 0; return NULL; }
    int scalar = (PyUnicode_CheckExact(value) || PyFloat_CheckExact(value) ||
                  PyLong_CheckExact(value) || PyBool_Check(value) || value == Py_None ||
                  Py_TYPE(value) == numpy_float);
    if (!scalar && !PyList_CheckExact(value) && !PyTuple_CheckExact(value) &&
        !PyDict_CheckExact(value)) {
        *supported = 0;
        return NULL;
    }
    PyObject *charge = PyObject_CallOneArg(sizeof_function, value);
    if (charge == NULL) return NULL;
    Py_ssize_t size = PyLong_AsSsize_t(charge);
    Py_DECREF(charge);
    if (size == -1 && PyErr_Occurred()) return NULL;
    if (size < 0 || size > *remaining) { *supported = 0; return NULL; }
    *remaining -= size;
    if (scalar) return Py_NewRef(value);
    if (PyList_CheckExact(value) || PyTuple_CheckExact(value)) {
        int tuple = PyTuple_CheckExact(value);
        Py_ssize_t count = tuple ? PyTuple_GET_SIZE(value) : PyList_GET_SIZE(value);
        PyObject *copied = tuple ? PyTuple_New(count) : PyList_New(count);
        if (copied == NULL) return NULL;
        for (Py_ssize_t i = 0; i < count; ++i) {
            PyObject *item = tuple ? PyTuple_GET_ITEM(value, i) : PyList_GET_ITEM(value, i);
            PyObject *child = copy_value(item, remaining, numpy_float, sizeof_function,
                                         depth + 1, supported);
            if (child == NULL) { Py_DECREF(copied); return NULL; }
            if (tuple) PyTuple_SET_ITEM(copied, i, child);
            else PyList_SET_ITEM(copied, i, child);
        }
        return copied;
    }
    /* The Python reference validates all dictionary key types before copying
     * any key or value. Keep that order, including unsupported-key fallback. */
    Py_ssize_t position = 0;
    PyObject *key, *item;
    while (PyDict_Next(value, &position, &key, &item)) {
        if (!PyUnicode_CheckExact(key)) { *supported = 0; return NULL; }
    }
    PyObject *copied = PyDict_New();
    if (copied == NULL) return NULL;
    position = 0;
    while (PyDict_Next(value, &position, &key, &item)) {
        PyObject *copied_key = copy_value(key, remaining, numpy_float, sizeof_function,
                                         depth + 1, supported);
        if (copied_key == NULL) { Py_DECREF(copied); return NULL; }
        PyObject *child = copy_value(item, remaining, numpy_float, sizeof_function,
                                    depth + 1, supported);
        if (child == NULL) { Py_DECREF(copied_key); Py_DECREF(copied); return NULL; }
        int status = PyDict_SetItem(copied, copied_key, child);
        Py_DECREF(copied_key);
        Py_DECREF(child);
        if (status < 0) { Py_DECREF(copied); return NULL; }
    }
    return copied;
}

static PyObject *
copy_plain(PyObject *self, PyObject *args)
{
    PyObject *value, *numpy_type, *sizeof_function;
    Py_ssize_t remaining;
    if (!PyArg_ParseTuple(args, "OnOO", &value, &remaining, &numpy_type, &sizeof_function))
        return NULL;
    if (!PyType_Check(numpy_type) || !PyCallable_Check(sizeof_function) || remaining < 0)
        Py_RETURN_NONE;
    /* Direct callers cannot supply callbacks or scalar classes with Python
     * hooks that could mutate a container during this traversal. */
    if (!PyCFunction_Check(sizeof_function) ||
        !(((PyTypeObject *)numpy_type)->tp_flags & Py_TPFLAGS_IMMUTABLETYPE) ||
        strcmp(((PyTypeObject *)numpy_type)->tp_name, "numpy.float64") != 0)
        Py_RETURN_NONE;
    PyObject *size_owner = PyCFunction_GetSelf(sizeof_function);
    if (size_owner == NULL || !PyModule_CheckExact(size_owner) ||
        strcmp(PyModule_GetName(size_owner), "sys") != 0) Py_RETURN_NONE;
    PyObject *name = PyObject_GetAttrString(sizeof_function, "__name__");
    if (name == NULL) return NULL;
    int valid_sizeof = PyUnicode_CheckExact(name) &&
                       PyUnicode_CompareWithASCIIString(name, "getsizeof") == 0;
    Py_DECREF(name);
    if (!valid_sizeof) Py_RETURN_NONE;
    int supported = 1;
    PyObject *copied = copy_value(value, &remaining, (PyTypeObject *)numpy_type,
                                  sizeof_function, 0, &supported);
    if (copied == NULL) {
        if (PyErr_Occurred()) return NULL;
        Py_RETURN_NONE;
    }
    return Py_BuildValue("(Nn)", copied, remaining);
}

static PyMethodDef methods[] = {
    {"copy_plain", copy_plain, METH_VARARGS, "Copy supported ordinary metadata with exact input byte charges."},
    {"prepared_current", prepared_current, METH_VARARGS,
     "Check canonical prepared-input identities and array metadata, or return None."},
    {NULL, NULL, 0, NULL}
};

static int
inputs_traverse(PyObject *module, visitproc visit, void *arg)
{
    InputModuleState *state = PyModule_GetState(module);
    for (int i = 0; i < KEY_COUNT; ++i) Py_VISIT(state->keys[i]);
    return 0;
}

static int
inputs_clear(PyObject *module)
{
    InputModuleState *state = PyModule_GetState(module);
    for (int i = 0; i < KEY_COUNT; ++i) Py_CLEAR(state->keys[i]);
    return 0;
}

static void
inputs_free(void *module)
{
    inputs_clear((PyObject *)module);
}

static struct PyModuleDef module = {
    PyModuleDef_HEAD_INIT, "_native_inputs", NULL, sizeof(InputModuleState), methods,
    NULL, inputs_traverse, inputs_clear, inputs_free
};

PyMODINIT_FUNC
PyInit__native_inputs(void)
{
    PyObject *result = PyModule_Create(&module);
    if (result == NULL) return NULL;
    InputModuleState *state = PyModule_GetState(result);
    for (int i = 0; i < KEY_COUNT; ++i) {
        state->keys[i] = PyUnicode_InternFromString(key_names[i]);
        if (state->keys[i] == NULL) { Py_DECREF(result); return NULL; }
    }
    return result;
}
