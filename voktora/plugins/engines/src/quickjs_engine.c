/* Moteur JavaScript : QuickJS-NG + colle « wasm1 ». La logique côté script est dans quickjs_prelude.js. */
#include <stdio.h>
#include "engine.h"
#include "quickjs.h"
#include "prelude.h"   /* généré depuis quickjs_prelude.js */

static JSContext *ctx;
static JSValue dispatch_fn;

static JSValue js_host(JSContext *c, JSValueConst self, int argc, JSValueConst *argv) {
    size_t len;
    const char *text = JS_ToCStringLen(c, &len, argv[0]);
    if (!text) return JS_EXCEPTION;
    int64_t reply = vk_host_call(text, (int32_t)len);
    JS_FreeCString(c, text);
    JSValue out = JS_NewStringLen(c, VK_PTR(reply), VK_LEN(reply));
    free(VK_PTR(reply));
    return out;
}

static JSValue js_log(JSContext *c, JSValueConst self, int argc, JSValueConst *argv) {
    int level = 0;
    size_t len;
    JS_ToInt32(c, &level, argv[0]);
    const char *text = JS_ToCStringLen(c, &len, argv[1]);
    if (!text) return JS_EXCEPTION;
    vk_log(level, text, (int32_t)len);
    JS_FreeCString(c, text);
    return JS_UNDEFINED;
}

/* Lecture d'un fichier du plugin ; le chemin est normalisé par le prélude et le bac à sable WASI borne l'accès. */
static JSValue js_read(JSContext *c, JSValueConst self, int argc, JSValueConst *argv) {
    const char *name = JS_ToCString(c, argv[0]);
    if (!name) return JS_EXCEPTION;
    char path[512];
    int n = snprintf(path, sizeof path, "/plugin/%s", name);
    JS_FreeCString(c, name);
    FILE *f = (n > 0 && n < (int)sizeof path) ? fopen(path, "rb") : NULL;
    if (!f) return JS_NULL;
    JSValue out = JS_NULL;
    fseek(f, 0, SEEK_END);
    long size = ftell(f);
    rewind(f);
    if (size >= 0 && size <= 4 * 1024 * 1024) {
        char *data = malloc((size_t)size + 1);
        if (data && fread(data, 1, (size_t)size, f) == (size_t)size) out = JS_NewStringLen(c, data, (size_t)size);
        free(data);
    }
    fclose(f);
    return out;
}

static int start(void) {
    JSRuntime *rt = JS_NewRuntime();
    if (!rt) return 0;
    JS_SetMaxStackSize(rt, 768 * 1024);
    ctx = JS_NewContext(rt);
    if (!ctx) return 0;
    JSValue global = JS_GetGlobalObject(ctx);
    JS_SetPropertyStr(ctx, global, "__host", JS_NewCFunction(ctx, js_host, "__host", 1));
    JS_SetPropertyStr(ctx, global, "__log", JS_NewCFunction(ctx, js_log, "__log", 2));
    JS_SetPropertyStr(ctx, global, "__read", JS_NewCFunction(ctx, js_read, "__read", 1));
    dispatch_fn = JS_Eval(ctx, PRELUDE, sizeof PRELUDE - 1, "voktora-prelude.js", JS_EVAL_TYPE_GLOBAL);
    JS_FreeValue(ctx, global);
    return JS_IsFunction(ctx, dispatch_fn);
}

__attribute__((export_name("voktora_plugin_dispatch"))) int64_t voktora_plugin_dispatch(char *ptr, int32_t len) {
    static const char failed[] = "{\"__plugin_error\":\"Moteur JavaScript : erreur interne ou mémoire insuffisante.\"}";
    if (!ctx && !start()) { free(ptr); ctx = NULL; return vk_pack(failed, sizeof failed - 1); }
    JSValue arg = JS_NewStringLen(ctx, ptr, (size_t)len);
    free(ptr);
    JSValue result = JS_Call(ctx, dispatch_fn, JS_UNDEFINED, 1, &arg);
    JS_FreeValue(ctx, arg);
    JSContext *job;
    while (JS_ExecutePendingJob(JS_GetRuntime(ctx), &job) > 0) {}   /* promesses */
    size_t n = 0;
    const char *text = JS_IsException(result) ? NULL : JS_ToCStringLen(ctx, &n, result);
    if (!text) JS_FreeValue(ctx, JS_GetException(ctx));
    int64_t out = text ? vk_pack(text, n) : vk_pack(failed, sizeof failed - 1);
    if (text) JS_FreeCString(ctx, text);
    JS_FreeValue(ctx, result);
    return out;
}
