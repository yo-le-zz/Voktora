/* Moteur Python : CPython (WASI) + colle « wasm1 ». La logique côté script est dans python_prelude.py. */
#define PY_SSIZE_T_CLEAN
#include <Python.h>
#include "engine.h"
#include "prelude.h"   /* généré depuis python_prelude.py */

static PyObject *dispatch_fn;

static PyObject *py_host(PyObject *self, PyObject *args) {
    const char *text;
    Py_ssize_t len;
    if (!PyArg_ParseTuple(args, "s#", &text, &len)) return NULL;
    int64_t reply = vk_host_call(text, (int32_t)len);
    PyObject *out = PyUnicode_DecodeUTF8(VK_PTR(reply), (Py_ssize_t)VK_LEN(reply), "replace");
    free(VK_PTR(reply));
    return out;
}

static PyObject *py_log(PyObject *self, PyObject *args) {
    int level;
    const char *text;
    Py_ssize_t len;
    if (!PyArg_ParseTuple(args, "is#", &level, &text, &len)) return NULL;
    vk_log(level, text, (int32_t)len);
    Py_RETURN_NONE;
}

static PyMethodDef methods[] = {{"host", py_host, METH_VARARGS, NULL}, {"log", py_log, METH_VARARGS, NULL},
                                {NULL, NULL, 0, NULL}};
static struct PyModuleDef module = {PyModuleDef_HEAD_INIT, "_voktora", NULL, -1, methods};
static PyObject *init_module(void) { return PyModule_Create(&module); }

static int start(void) {
    PyImport_AppendInittab("_voktora", init_module);
    PyConfig config;
    PyConfig_InitIsolatedConfig(&config);
    config.site_import = 0;
    config.write_bytecode = 0;
    config.module_search_paths_set = 1;
    PyStatus status = PyWideStringList_Append(&config.module_search_paths, L"/python/stdlib.zip");
    if (!PyStatus_Exception(status)) status = PyWideStringList_Append(&config.module_search_paths, L"/plugin");
    if (!PyStatus_Exception(status)) status = Py_InitializeFromConfig(&config);
    PyConfig_Clear(&config);
    if (PyStatus_Exception(status)) return 0;
    PyObject *globals = PyDict_New();
    PyDict_SetItemString(globals, "__builtins__", PyEval_GetBuiltins());
    PyObject *done = PyRun_String(PRELUDE, Py_file_input, globals, globals);
    if (!done) { PyErr_Print(); return 0; }
    Py_DECREF(done);
    dispatch_fn = PyDict_GetItemString(globals, "dispatch");
    return dispatch_fn != NULL;
}

__attribute__((export_name("voktora_plugin_dispatch"))) int64_t voktora_plugin_dispatch(char *ptr, int32_t len) {
    static const char failed[] = "{\"__plugin_error\":\"Moteur Python : erreur interne ou mémoire insuffisante.\"}";
    if (!dispatch_fn && !start()) { free(ptr); return vk_pack(failed, sizeof failed - 1); }
    PyObject *result = PyObject_CallFunction(dispatch_fn, "s#", ptr, (Py_ssize_t)len);
    free(ptr);
    Py_ssize_t n = 0;
    const char *text = result ? PyUnicode_AsUTF8AndSize(result, &n) : NULL;
    if (!text) PyErr_Clear();
    int64_t out = text ? vk_pack(text, (size_t)n) : vk_pack(failed, sizeof failed - 1);
    Py_XDECREF(result);
    return out;
}
