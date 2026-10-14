#include <stdlib.h>
#include <string.h>

typedef struct { char *buf; int len; } Slice;
static char *chat_data;
static int free_count;

void *NewSdk(void) { return malloc(1); }
void DestroySdk(void *sdk) { free(sdk); }
int Init(void *sdk, const char *corp, const char *secret) { return sdk && *corp && *secret ? 0 : 10000; }
Slice *NewSlice(void) { return calloc(1, sizeof(Slice)); }
void FreeSlice(Slice *slice) { free(slice->buf); free(slice); free_count++; }
char *GetContentFromSlice(Slice *slice) { return slice->buf; }
int GetSliceLen(Slice *slice) { return slice->len; }
void SetChatData(const char *data) { free(chat_data); chat_data = strdup(data); }
int FreeCount(void) { return free_count; }

static int set_result(Slice *slice, const char *data) {
    slice->buf = strdup(data);
    slice->len = (int)strlen(data);
    return 0;
}

int GetChatData(void *sdk, unsigned long long seq, unsigned int limit,
                const char *proxy, const char *password, int timeout, Slice *slice) {
    if (!sdk || limit != 100 || timeout != 20 || *proxy || *password) return 10000;
    return set_result(slice, chat_data ? chat_data : "{\"errcode\":0,\"chatdata\":[]}");
}

int DecryptData(const char *key, const char *message, Slice *slice) {
    if (strcmp(key, "test-session-key")) return 10006;
    return set_result(slice, message);
}
