/* ABI « wasm1 » commune aux moteurs JavaScript et Python (réacteur WASI). */
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

__attribute__((import_module("voktora"), import_name("host_call"))) int64_t vk_host_call(const char *ptr, int32_t len);
__attribute__((import_module("voktora"), import_name("log"))) void vk_log(int32_t level, const char *ptr, int32_t len);

__attribute__((export_name("voktora_alloc"))) void *voktora_alloc(int32_t len) { return malloc(len > 0 ? (size_t)len : 1); }
__attribute__((export_name("voktora_free"))) void voktora_free(void *ptr, int32_t len) { (void)len; free(ptr); }

static int64_t vk_pack(const char *text, size_t len) {
    char *out = malloc(len ? len : 1);
    if (!out) return 0;
    memcpy(out, text, len);
    return (int64_t)(((uint64_t)(uintptr_t)out << 32) | (uint64_t)len);
}
#define VK_PTR(v) ((char *)(uintptr_t)((uint64_t)(v) >> 32))
#define VK_LEN(v) ((size_t)((uint64_t)(v) & 0xffffffffu))
