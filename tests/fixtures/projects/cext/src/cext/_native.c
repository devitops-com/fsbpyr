/* The number in the argument, parsed with the function parse.h names, doubled. That is Python's
   PyOS_strtol, and of glibc the extension needs only errno (GLIBC_2.2.5, GLIBC_2.17 on aarch64)
   wherever it is compiled. The tests of an extension above the baseline name glibc's strtol
   there instead: glibc 2.38 redirects strtol to __isoc23_strtol (GLIBC_2.38) under _GNU_SOURCE,
   which Python.h defines, so a build against glibc 2.38 or newer needs that version. */
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include <errno.h>
#include <stdlib.h>

#include "parse.h"

static PyObject *twice(PyObject *self, PyObject *arg) {
    const char *text = PyUnicode_AsUTF8(arg);
    char *end;
    long value;
    if (text == NULL) {
        return NULL;
    }
    errno = 0;
    value = PARSE(text, &end, 10);
    if (*text == '\0' || *end != '\0' || errno == ERANGE) {
        return PyErr_Format(PyExc_ValueError, "not a long integer: %s", text);
    }
    return PyLong_FromLong(value * 2);
}

static PyMethodDef methods[] = {
    {"twice", twice, METH_O, "The number in the argument doubled."},
    {NULL, NULL, 0, NULL},
};

static struct PyModuleDef module = {PyModuleDef_HEAD_INIT, "cext._native", NULL, 0, methods};

PyMODINIT_FUNC PyInit__native(void) {
    return PyModule_Create(&module);
}
