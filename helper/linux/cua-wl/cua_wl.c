// cua-wl: tiny Wayland sidecar for the OpenCode Computer Use Linux helper.
//
// Speaks a line-oriented command protocol on stdin/stdout (one JSON response
// per line) and provides:
//   - output (monitor) and toplevel (window) enumeration for COSMIC/Wayland
//     using ext-foreign-toplevel-list-v1 + cosmic-toplevel-info-unstable-v1
//   - window actions (activate, close, minimize/maximize/fullscreen) via
//     cosmic-toplevel-management-unstable-v1 when available
//   - screen and per-window capture via ext-image-copy-capture-v1 + wl_shm
//
// Commands:
//   list
//   capture_output <output-name> <raw-out-path>
//   capture_toplevel <toplevel-id> <raw-out-path>
//   activate|close|minimize|unminimize|maximize|unmaximize|fullscreen|unfullscreen <toplevel-id>
//   quit
//
// The helper is intentionally dependency-light: wayland-client + wl_shm.

#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <poll.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>

#include <wayland-client.h>
#include "protocols/ext-foreign-toplevel-list-v1-client.h"
#include "protocols/cosmic-toplevel-info-unstable-v1-client.h"
#include "protocols/cosmic-toplevel-management-unstable-v1-client.h"
#include "protocols/ext-image-capture-source-v1-client.h"
#include "protocols/ext-image-copy-capture-v1-client.h"

// Stub interface descriptors for workspace types referenced by the generated
// cosmic-toplevel-info protocol glue (we do not bind workspace objects).
const struct wl_interface zcosmic_workspace_handle_v1_interface = {"zcosmic_workspace_handle_v1", 1, 0, NULL, 0, NULL};
const struct wl_interface ext_workspace_handle_v1_interface = {"ext_workspace_handle_v1", 1, 0, NULL, 0, NULL};

#define ARRAY_LEN(a) (sizeof(a) / sizeof((a)[0]))
#define MAX_OUTPUTS 16
#define MAX_TOPLEVELS 128
#define WAYLAND_ID_BASE 1000000000000ULL

typedef struct Output Output;
typedef struct Toplevel Toplevel;

struct Output {
    struct wl_output *wl;
    uint32_t global_name;
    char name[128];
    char description[256];
    char make[128];
    char model[128];
    int32_t x, y;
    int32_t phys_w, phys_h;
    int32_t width, height;
    int32_t scale;
    int32_t transform;
    int has_mode;
    int done;
    int cursor_valid;
    int32_t cursor_x, cursor_y;
};

struct Toplevel {
    struct ext_foreign_toplevel_handle_v1 *foreign;
    struct zcosmic_toplevel_handle_v1 *cosmic;
    char identifier[256];
    char title[1024];
    char app_id[256];
    // State flags indexed by cosmic-toplevel-info state enum:
    // 0 maximized, 1 minimized, 2 activated, 3 fullscreen, 4 sticky
    unsigned char state[8];
    struct wl_output *geom_output;
    int32_t rel_x, rel_y, geom_w, geom_h;
    int has_geometry;
    int closed;
    int foreign_done;
    uint64_t wid;
    int in_use;
};

typedef struct {
    struct wl_display *dpy;
    struct wl_registry *registry;
    struct wl_shm *shm;
    struct wl_seat *seat;
    uint32_t seat_name;

    struct ext_foreign_toplevel_list_v1 *foreign_list;
    struct zcosmic_toplevel_info_v1 *toplevel_info;
    struct zcosmic_toplevel_manager_v1 *toplevel_manager;
    struct ext_output_image_capture_source_manager_v1 *output_source_mgr;
    struct ext_foreign_toplevel_image_capture_source_manager_v1 *toplevel_source_mgr;
    struct ext_image_copy_capture_manager_v1 *capture_mgr;
    struct wl_pointer *pointer;
    int cursor_sessions_ready;

    uint32_t info_version;
    uint32_t manager_version;
    uint32_t seat_version;

    Output outputs[MAX_OUTPUTS];
    int n_outputs;
    Toplevel toplevels[MAX_TOPLEVELS];
    int n_toplevels;
    int next_serial;
    int cosmic_events;
} App;

static void wl_log(const char *fmt, ...) {
    va_list ap;
    va_start(ap, fmt);
    vfprintf(stderr, fmt, ap);
    va_end(ap);
    fputc('\n', stderr);
}

// ---------------------------------------------------------------------------
// JSON helpers
// ---------------------------------------------------------------------------

static void json_string(FILE *f, const char *s) {
    fputc('"', f);
    if (s) {
        for (const unsigned char *p = (const unsigned char *)s; *p; p++) {
            switch (*p) {
                case '"': fputs("\\\"", f); break;
                case '\\': fputs("\\\\", f); break;
                case '\b': fputs("\\b", f); break;
                case '\f': fputs("\\f", f); break;
                case '\n': fputs("\\n", f); break;
                case '\r': fputs("\\r", f); break;
                case '\t': fputs("\\t", f); break;
                default:
                    if (*p < 0x20) fprintf(f, "\\u%04x", *p);
                    else fputc(*p, f);
            }
        }
    }
    fputc('"', f);
}

static uint64_t fnv1a64(const char *s) {
    uint64_t h = 1469598103934665603ULL;
    for (const unsigned char *p = (const unsigned char *)s; *p; p++) {
        h ^= (uint64_t)*p;
        h *= 1099511628211ULL;
    }
    return h;
}

static uint64_t toplevel_wid(const Toplevel *t) {
    if (t->wid) return t->wid;
    char key[1600];
    if (t->identifier[0]) snprintf(key, sizeof key, "id:%s", t->identifier);
    else if (t->title[0] || t->app_id[0]) snprintf(key, sizeof key, "ta:%s:%s", t->app_id, t->title);
    else snprintf(key, sizeof key, "ptr:%p", (const void *)t->foreign);
    uint64_t h = fnv1a64(key);
    uint64_t wid = WAYLAND_ID_BASE + (h & 0xFFFFFFFFFFULL);
    return wid;
}

// ---------------------------------------------------------------------------
// Output handling
// ---------------------------------------------------------------------------

static Output *find_output_by_wl(App *app, struct wl_output *wl) {
    for (int i = 0; i < app->n_outputs; i++)
        if (app->outputs[i].wl == wl) return &app->outputs[i];
    return NULL;
}

static Output *find_output_by_name(App *app, const char *name) {
    for (int i = 0; i < app->n_outputs; i++)
        if (strcmp(app->outputs[i].name, name) == 0) return &app->outputs[i];
    return NULL;
}

static void output_geometry(void *data, struct wl_output *wl, int32_t x, int32_t y,
                            int32_t physical_width, int32_t physical_height, int32_t subpixel,
                            const char *make, const char *model, int32_t transform) {
    (void)wl;
    (void)subpixel;
    Output *o = data;
    o->x = x;
    o->y = y;
    o->phys_w = physical_width;
    o->phys_h = physical_height;
    o->transform = transform;
    if (make) snprintf(o->make, sizeof o->make, "%s", make);
    if (model) snprintf(o->model, sizeof o->model, "%s", model);
}

static void output_mode(void *data, struct wl_output *wl, uint32_t flags, int32_t width,
                        int32_t height, int32_t refresh) {
    (void)wl;
    (void)refresh;
    Output *o = data;
    if (flags & WL_OUTPUT_MODE_CURRENT) {
        o->width = width;
        o->height = height;
        o->has_mode = 1;
    }
}

static void output_done(void *data, struct wl_output *wl) {
    (void)wl;
    Output *o = data;
    o->done = 1;
}

static void output_scale(void *data, struct wl_output *wl, int32_t factor) {
    (void)wl;
    Output *o = data;
    o->scale = factor > 0 ? factor : 1;
}

static void output_name(void *data, struct wl_output *wl, const char *name) {
    (void)wl;
    Output *o = data;
    if (name) snprintf(o->name, sizeof o->name, "%s", name);
}

static void output_description(void *data, struct wl_output *wl, const char *description) {
    (void)wl;
    Output *o = data;
    if (description) snprintf(o->description, sizeof o->description, "%s", description);
}

static const struct wl_output_listener output_listener = {
    .geometry = output_geometry,
    .mode = output_mode,
    .done = output_done,
    .scale = output_scale,
    .name = output_name,
    .description = output_description,
};

// ---------------------------------------------------------------------------
// Toplevel handling
// ---------------------------------------------------------------------------

static Toplevel *toplevel_by_wid(App *app, uint64_t wid) {
    for (int i = 0; i < app->n_toplevels; i++)
        if (app->toplevels[i].in_use && toplevel_wid(&app->toplevels[i]) == wid) return &app->toplevels[i];
    return NULL;
}

static void compact_toplevels(App *app) {
    // Drop closed entries and keep array compact enough.
    int w = 0;
    for (int i = 0; i < app->n_toplevels; i++) {
        if (app->toplevels[i].in_use) {
            if (w != i) app->toplevels[w] = app->toplevels[i];
            w++;
        }
    }
    for (int i = w; i < app->n_toplevels; i++) memset(&app->toplevels[i], 0, sizeof(Toplevel));
    app->n_toplevels = w;
}

static void cosmic_handle_closed(void *data, struct zcosmic_toplevel_handle_v1 *h) {
    (void)h;
    Toplevel *t = data;
    t->closed = 1;
}
static void cosmic_handle_done(void *data, struct zcosmic_toplevel_handle_v1 *h) {
    (void)data; (void)h;
}
static void cosmic_handle_title(void *data, struct zcosmic_toplevel_handle_v1 *h, const char *title) {
    (void)h;
    Toplevel *t = data;
    if (title) snprintf(t->title, sizeof t->title, "%s", title);
}
static void cosmic_handle_app_id(void *data, struct zcosmic_toplevel_handle_v1 *h, const char *app_id) {
    (void)h;
    Toplevel *t = data;
    if (app_id) snprintf(t->app_id, sizeof t->app_id, "%s", app_id);
}
static void cosmic_handle_output_enter(void *data, struct zcosmic_toplevel_handle_v1 *h, struct wl_output *out) {
    (void)data; (void)h; (void)out;
}
static void cosmic_handle_output_leave(void *data, struct zcosmic_toplevel_handle_v1 *h, struct wl_output *out) {
    (void)h;
    Toplevel *t = data;
    if (t->geom_output == out && t->has_geometry) {
        // Keep the last known geometry; compositor usually sends a new one if moving.
    }
}
static void cosmic_handle_workspace_enter(void *data, struct zcosmic_toplevel_handle_v1 *h, struct zcosmic_workspace_handle_v1 *ws) {
    (void)data; (void)h; (void)ws;
}
static void cosmic_handle_workspace_leave(void *data, struct zcosmic_toplevel_handle_v1 *h, struct zcosmic_workspace_handle_v1 *ws) {
    (void)data; (void)h; (void)ws;
}
static void cosmic_handle_state(void *data, struct zcosmic_toplevel_handle_v1 *h, struct wl_array *state) {
    (void)h;
    Toplevel *t = data;
    // Mark progress so the startup settle loop can detect initial events.
    // (The App pointer is stored as the global listener data; see app_settle.)
    memset(t->state, 0, sizeof t->state);
    if (!state) return;
    // cosmic-protocols emits the state enum values as uint8_t entries.
    unsigned char *p = (unsigned char *)state->data;
    if (state->size == 0) return;
    // Heuristic: if all entries look like 32-bit values with high bytes zero and
    // the size is a multiple of 4 with no valid byte beyond 4 for the larger
    // interpretation, cosmic-comp currently sends bytes. Handle both layouts.
    int as_u32 = 0;
    if (state->size % 4 == 0) {
        int ok = 1, any_nonzero_word = 0;
        for (size_t i = 0; i < state->size; i += 4) {
            uint32_t v;
            memcpy(&v, (char *)state->data + i, 4);
            uint8_t b0 = p[i], b1 = p[i + 1], b2 = p[i + 2], b3 = p[i + 3];
            if (v <= 7) {
                if (v > 0) any_nonzero_word = 1;
                (void)b1;
            } else if ((b1 == 0 && b2 == 0 && b3 == 0) && b0 <= 7) {
                ok = 0;
                break;
            } else {
                ok = 0;
                break;
            }
        }
        // If the first byte of the array is > 4 and the data has the u32
        // pattern, treat as u32. Most states arrays contain only byte values.
        if (ok && any_nonzero_word) as_u32 = 1;
    }
    if (as_u32) {
        for (size_t i = 0; i < state->size; i += 4) {
            uint32_t v;
            memcpy(&v, (char *)state->data + i, 4);
            if (v < 8) t->state[v] = 1;
        }
    } else {
        for (size_t i = 0; i < state->size; i++) {
            if (p[i] < 8) t->state[p[i]] = 1;
        }
    }
}
static void cosmic_handle_geometry(void *data, struct zcosmic_toplevel_handle_v1 *h,
                                  struct wl_output *output, int32_t x, int32_t y,
                                  int32_t width, int32_t height) {
    (void)h;
    Toplevel *t = data;
    t->geom_output = output;
    t->rel_x = x;
    t->rel_y = y;
    t->geom_w = width;
    t->geom_h = height;
    t->has_geometry = 1;
}
static void cosmic_handle_ext_workspace_enter(void *data, struct zcosmic_toplevel_handle_v1 *h, struct ext_workspace_handle_v1 *ws) {
    (void)data; (void)h; (void)ws;
}
static void cosmic_handle_ext_workspace_leave(void *data, struct zcosmic_toplevel_handle_v1 *h, struct ext_workspace_handle_v1 *ws) {
    (void)data; (void)h; (void)ws;
}

static const struct zcosmic_toplevel_handle_v1_listener cosmic_handle_listener = {
    .closed = cosmic_handle_closed,
    .done = cosmic_handle_done,
    .title = cosmic_handle_title,
    .app_id = cosmic_handle_app_id,
    .output_enter = cosmic_handle_output_enter,
    .output_leave = cosmic_handle_output_leave,
    .workspace_enter = cosmic_handle_workspace_enter,
    .workspace_leave = cosmic_handle_workspace_leave,
    .state = cosmic_handle_state,
    .geometry = cosmic_handle_geometry,
    .ext_workspace_enter = cosmic_handle_ext_workspace_enter,
    .ext_workspace_leave = cosmic_handle_ext_workspace_leave,
};

static void foreign_handle_title(void *data, struct ext_foreign_toplevel_handle_v1 *h, const char *title) {
    (void)h;
    Toplevel *t = data;
    if (title) snprintf(t->title, sizeof t->title, "%s", title);
}
static void foreign_handle_app_id(void *data, struct ext_foreign_toplevel_handle_v1 *h, const char *app_id) {
    (void)h;
    Toplevel *t = data;
    if (app_id) snprintf(t->app_id, sizeof t->app_id, "%s", app_id);
}
static void foreign_handle_identifier(void *data, struct ext_foreign_toplevel_handle_v1 *h, const char *identifier) {
    (void)h;
    Toplevel *t = data;
    if (identifier) snprintf(t->identifier, sizeof t->identifier, "%s", identifier);
}
static void foreign_handle_done(void *data, struct ext_foreign_toplevel_handle_v1 *h) {
    (void)h;
    Toplevel *t = data;
    t->foreign_done = 1;
}
static void foreign_handle_closed(void *data, struct ext_foreign_toplevel_handle_v1 *h) {
    (void)h;
    Toplevel *t = data;
    t->closed = 1;
}

static const struct ext_foreign_toplevel_handle_v1_listener foreign_handle_listener = {
    .title = foreign_handle_title,
    .app_id = foreign_handle_app_id,
    .identifier = foreign_handle_identifier,
    .done = foreign_handle_done,
    .closed = foreign_handle_closed,
};

static void foreign_list_toplevel(void *data, struct ext_foreign_toplevel_list_v1 *list,
                                  struct ext_foreign_toplevel_handle_v1 *handle) {
    (void)list;
    App *app = data;
    compact_toplevels(app);
    if (app->n_toplevels >= MAX_TOPLEVELS) {
        ext_foreign_toplevel_handle_v1_destroy(handle);
        return;
    }
    Toplevel *t = &app->toplevels[app->n_toplevels++];
    memset(t, 0, sizeof *t);
    t->in_use = 1;
    t->foreign = handle;
    ext_foreign_toplevel_handle_v1_add_listener(handle, &foreign_handle_listener, t);
    if (app->toplevel_info) {
        t->cosmic = zcosmic_toplevel_info_v1_get_cosmic_toplevel(app->toplevel_info, handle);
        if (t->cosmic)
            zcosmic_toplevel_handle_v1_add_listener(t->cosmic, &cosmic_handle_listener, t);
    }
}
static void foreign_list_finished(void *data, struct ext_foreign_toplevel_list_v1 *list) {
    (void)data; (void)list;
}
static const struct ext_foreign_toplevel_list_v1_listener foreign_list_listener = {
    .toplevel = foreign_list_toplevel,
    .finished = foreign_list_finished,
};

static void info_toplevel(void *data, struct zcosmic_toplevel_info_v1 *info, struct zcosmic_toplevel_handle_v1 *h) {
    (void)data; (void)info; (void)h;
}
static void info_finished(void *data, struct zcosmic_toplevel_info_v1 *info) {
    (void)data; (void)info;
}
static void info_done(void *data, struct zcosmic_toplevel_info_v1 *info) {
    (void)data; (void)info;
}
static const struct zcosmic_toplevel_info_v1_listener info_listener = {
    .toplevel = info_toplevel,
    .finished = info_finished,
    .done = info_done,
};

static void mgr_capabilities(void *data, struct zcosmic_toplevel_manager_v1 *m, struct wl_array *caps) {
    (void)data; (void)m; (void)caps;
}
static const struct zcosmic_toplevel_manager_v1_listener mgr_listener = {
    .capabilities = mgr_capabilities,
};

// ---------------------------------------------------------------------------
// Pointer + cursor position tracking (ext-image-copy-capture cursor sessions)
// ---------------------------------------------------------------------------

static void ptr_enter(void *d, struct wl_pointer *p, uint32_t serial, struct wl_surface *s, wl_fixed_t x, wl_fixed_t y) { (void)d;(void)p;(void)serial;(void)s;(void)x;(void)y; }
static void ptr_leave(void *d, struct wl_pointer *p, uint32_t serial, struct wl_surface *s) { (void)d;(void)p;(void)serial;(void)s; }
static void ptr_motion(void *d, struct wl_pointer *p, uint32_t time, wl_fixed_t x, wl_fixed_t y) { (void)d;(void)p;(void)time;(void)x;(void)y; }
static void ptr_button(void *d, struct wl_pointer *p, uint32_t serial, uint32_t time, uint32_t button, uint32_t state) { (void)d;(void)p;(void)serial;(void)time;(void)button;(void)state; }
static void ptr_axis(void *d, struct wl_pointer *p, uint32_t time, uint32_t axis, wl_fixed_t value) { (void)d;(void)p;(void)time;(void)axis;(void)value; }

static const struct wl_pointer_listener pointer_listener = {
    .enter = ptr_enter,
    .leave = ptr_leave,
    .motion = ptr_motion,
    .button = ptr_button,
    .axis = ptr_axis,
};

static void seat_capabilities(void *data, struct wl_seat *seat, uint32_t caps) {
    App *app = data;
    if ((caps & WL_SEAT_CAPABILITY_POINTER) && !app->pointer) {
        app->pointer = wl_seat_get_pointer(seat);
        wl_pointer_add_listener(app->pointer, &pointer_listener, app);
    }
}

static const struct wl_seat_listener seat_listener = {
    .capabilities = seat_capabilities,
};

typedef struct {
    struct ext_image_copy_capture_cursor_session_v1 *cs;
    Output *out;
} CursorSession;

static CursorSession g_cursor_sessions[MAX_OUTPUTS];
static int g_n_cursor_sessions = 0;

static void cursor_enter(void *data, struct ext_image_copy_capture_cursor_session_v1 *cs) {
    (void)cs;
    CursorSession *c = data;
    if (c && c->out) c->out->cursor_valid = 1;
}
static void cursor_leave(void *data, struct ext_image_copy_capture_cursor_session_v1 *cs) {
    (void)cs;
    CursorSession *c = data;
    if (c && c->out) c->out->cursor_valid = 0;
}
static void cursor_position(void *data, struct ext_image_copy_capture_cursor_session_v1 *cs, int32_t x, int32_t y) {
    (void)cs;
    CursorSession *c = data;
    if (c && c->out) {
        c->out->cursor_valid = 1;
        c->out->cursor_x = x;
        c->out->cursor_y = y;
    }
}
static void cursor_hotspot(void *data, struct ext_image_copy_capture_cursor_session_v1 *cs, int32_t x, int32_t y) {
    (void)data;(void)cs;(void)x;(void)y;
}
static const struct ext_image_copy_capture_cursor_session_v1_listener cursor_listener = {
    .enter = cursor_enter,
    .leave = cursor_leave,
    .position = cursor_position,
    .hotspot = cursor_hotspot,
};

static void setup_cursor_sessions(App *app) {
    if (app->cursor_sessions_ready) return;
    if (!app->pointer || !app->capture_mgr || !app->output_source_mgr) return;
    app->cursor_sessions_ready = 1;
    for (int i = 0; i < app->n_outputs && g_n_cursor_sessions < MAX_OUTPUTS; i++) {
        Output *o = &app->outputs[i];
        struct ext_image_capture_source_v1 *src =
            ext_output_image_capture_source_manager_v1_create_source(app->output_source_mgr, o->wl);
        if (!src) continue;
        struct ext_image_copy_capture_cursor_session_v1 *cs =
            ext_image_copy_capture_manager_v1_create_pointer_cursor_session(app->capture_mgr, src, app->pointer);
        ext_image_capture_source_v1_destroy(src);
        if (!cs) continue;
        CursorSession *c = &g_cursor_sessions[g_n_cursor_sessions++];
        c->cs = cs;
        c->out = o;
        ext_image_copy_capture_cursor_session_v1_add_listener(cs, &cursor_listener, c);
    }
}

// ---------------------------------------------------------------------------
// Registry
// ---------------------------------------------------------------------------

static void registry_global(void *data, struct wl_registry *registry, uint32_t name,
                            const char *interface, uint32_t version) {
    App *app = data;
    if (strcmp(interface, wl_output_interface.name) == 0) {
        if (app->n_outputs >= MAX_OUTPUTS) return;
        Output *o = &app->outputs[app->n_outputs++];
        memset(o, 0, sizeof *o);
        o->scale = 1;
        o->global_name = name;
        uint32_t v = version < 4 ? version : 4;
        o->wl = wl_registry_bind(registry, name, &wl_output_interface, v);
        wl_output_add_listener(o->wl, &output_listener, o);
    } else if (strcmp(interface, wl_shm_interface.name) == 0) {
        app->shm = wl_registry_bind(registry, name, &wl_shm_interface, 1);
    } else if (strcmp(interface, wl_seat_interface.name) == 0) {
        app->seat = wl_registry_bind(registry, name, &wl_seat_interface, 1);
        wl_seat_add_listener(app->seat, &seat_listener, app);
        app->seat_name = name;
    } else if (strcmp(interface, ext_foreign_toplevel_list_v1_interface.name) == 0) {
        app->foreign_list = wl_registry_bind(registry, name, &ext_foreign_toplevel_list_v1_interface, 1);
        ext_foreign_toplevel_list_v1_add_listener(app->foreign_list, &foreign_list_listener, app);
    } else if (strcmp(interface, zcosmic_toplevel_info_v1_interface.name) == 0) {
        uint32_t v = version < 3 ? version : 3;
        app->info_version = v;
        app->toplevel_info = wl_registry_bind(registry, name, &zcosmic_toplevel_info_v1_interface, v);
        zcosmic_toplevel_info_v1_add_listener(app->toplevel_info, &info_listener, app);
    } else if (strcmp(interface, zcosmic_toplevel_manager_v1_interface.name) == 0) {
        uint32_t v = version < 4 ? version : 4;
        app->manager_version = v;
        app->toplevel_manager = wl_registry_bind(registry, name, &zcosmic_toplevel_manager_v1_interface, v);
        zcosmic_toplevel_manager_v1_add_listener(app->toplevel_manager, &mgr_listener, app);
    } else if (strcmp(interface, ext_output_image_capture_source_manager_v1_interface.name) == 0) {
        app->output_source_mgr = wl_registry_bind(registry, name, &ext_output_image_capture_source_manager_v1_interface, 1);
    } else if (strcmp(interface, ext_foreign_toplevel_image_capture_source_manager_v1_interface.name) == 0) {
        app->toplevel_source_mgr = wl_registry_bind(registry, name, &ext_foreign_toplevel_image_capture_source_manager_v1_interface, 1);
    } else if (strcmp(interface, ext_image_copy_capture_manager_v1_interface.name) == 0) {
        app->capture_mgr = wl_registry_bind(registry, name, &ext_image_copy_capture_manager_v1_interface, 1);
    }
}

static void registry_global_remove(void *data, struct wl_registry *registry, uint32_t name) {
    (void)data; (void)registry; (void)name;
}

static const struct wl_registry_listener registry_listener = {
    .global = registry_global,
    .global_remove = registry_global_remove,
};

// ---------------------------------------------------------------------------
// Setup / teardown
// ---------------------------------------------------------------------------

static int64_t monotonic_ms(void);

static int app_has_cosmic_data(App *app) {
    for (int i = 0; i < app->n_toplevels; i++) {
        Toplevel *t = &app->toplevels[i];
        if (!t->in_use || t->closed) continue;
        if (t->has_geometry) return 1;
        for (int j = 0; j < 8; j++)
            if (t->state[j]) return 1;
    }
    return 0;
}

static int app_init(App *app) {
    memset(app, 0, sizeof *app);
    app->dpy = wl_display_connect(NULL);
    if (!app->dpy) {
        wl_log("cua-wl: could not connect to Wayland display");
        return -1;
    }
    app->registry = wl_display_get_registry(app->dpy);
    wl_registry_add_listener(app->registry, &registry_listener, app);
    wl_display_roundtrip(app->dpy);
    // Initial foreign toplevels arrive immediately; cosmic extension state
    // (states, geometry) is delivered on the compositor's next refresh tick.
    wl_display_roundtrip(app->dpy);
    int64_t deadline = monotonic_ms() + 300;
    while (!app_has_cosmic_data(app) && monotonic_ms() < deadline) {
        wl_display_dispatch_pending(app->dpy);
        wl_display_flush(app->dpy);
        struct pollfd pfd = {.fd = wl_display_get_fd(app->dpy), .events = POLLIN, .revents = 0};
        int pr = poll(&pfd, 1, 20);
        if (pr > 0 && (pfd.revents & POLLIN)) wl_display_dispatch(app->dpy);
    }
    for (int i = 0; i < 2; i++) wl_display_roundtrip(app->dpy);
    setup_cursor_sessions(app);
    if (app->cursor_sessions_ready) wl_display_roundtrip(app->dpy);
    return 0;
}

static void app_finish(App *app) {
    for (int i = 0; i < g_n_cursor_sessions; i++) {
        if (g_cursor_sessions[i].cs) ext_image_copy_capture_cursor_session_v1_destroy(g_cursor_sessions[i].cs);
    }
    g_n_cursor_sessions = 0;
    if (app->pointer) wl_pointer_destroy(app->pointer);
    for (int i = 0; i < app->n_toplevels; i++) {
        if (!app->toplevels[i].in_use) continue;
        if (app->toplevels[i].cosmic) zcosmic_toplevel_handle_v1_destroy(app->toplevels[i].cosmic);
        if (app->toplevels[i].foreign) ext_foreign_toplevel_handle_v1_destroy(app->toplevels[i].foreign);
    }
    for (int i = 0; i < app->n_outputs; i++) {
        if (app->outputs[i].wl) wl_output_destroy(app->outputs[i].wl);
    }
    if (app->toplevel_manager) zcosmic_toplevel_manager_v1_destroy(app->toplevel_manager);
    if (app->toplevel_info) zcosmic_toplevel_info_v1_destroy(app->toplevel_info);
    if (app->foreign_list) ext_foreign_toplevel_list_v1_destroy(app->foreign_list);
    if (app->capture_mgr) ext_image_copy_capture_manager_v1_destroy(app->capture_mgr);
    if (app->toplevel_source_mgr) ext_foreign_toplevel_image_capture_source_manager_v1_destroy(app->toplevel_source_mgr);
    if (app->output_source_mgr) ext_output_image_capture_source_manager_v1_destroy(app->output_source_mgr);
    if (app->seat) wl_seat_destroy(app->seat);
    if (app->shm) wl_shm_destroy(app->shm);
    if (app->registry) wl_registry_destroy(app->registry);
    if (app->dpy) wl_display_disconnect(app->dpy);
}

static void app_refresh(App *app) {
    // Pump pending events and drop closed toplevels. Use a short roundtrip;
    // events that arrive between requests are queued on the display fd.
    wl_display_dispatch_pending(app->dpy);
    wl_display_roundtrip(app->dpy);
    compact_toplevels(app);
}

static int64_t monotonic_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}

// Pump the Wayland queue until *flag becomes non-zero or timeout expires.
// Returns 1 when flag was set, 0 on timeout, -1 on display error.
// ---------------------------------------------------------------------------
// Capture
// ---------------------------------------------------------------------------

typedef struct {
    int done;
    int stopped;
    uint32_t width, height;
    int has_size;
    int have_xrgb;
    int have_argb;
    int have_abgr;
    int have_xbgr;
} SessionState;

static void session_buffer_size(void *data, struct ext_image_copy_capture_session_v1 *s, uint32_t w, uint32_t h) {
    (void)s;
    SessionState *st = data;
    st->width = w;
    st->height = h;
    st->has_size = 1;
}
static void session_shm_format(void *data, struct ext_image_copy_capture_session_v1 *s, uint32_t fmt) {
    (void)s;
    SessionState *st = data;
    if (fmt == WL_SHM_FORMAT_XRGB8888) st->have_xrgb = 1;
    if (fmt == WL_SHM_FORMAT_ARGB8888) st->have_argb = 1;
    if (fmt == WL_SHM_FORMAT_ABGR8888) st->have_abgr = 1;
    if (fmt == WL_SHM_FORMAT_XBGR8888) st->have_xbgr = 1;
}
static void session_dmabuf_device(void *data, struct ext_image_copy_capture_session_v1 *s, struct wl_array *dev) {
    (void)data; (void)s; (void)dev;
}
static void session_dmabuf_format(void *data, struct ext_image_copy_capture_session_v1 *s, uint32_t fmt, struct wl_array *mods) {
    (void)data; (void)s; (void)fmt; (void)mods;
}
static void session_done(void *data, struct ext_image_copy_capture_session_v1 *s) {
    (void)s;
    SessionState *st = data;
    st->done = 1;
}
static void session_stopped(void *data, struct ext_image_copy_capture_session_v1 *s) {
    (void)s;
    SessionState *st = data;
    st->stopped = 1;
}
static const struct ext_image_copy_capture_session_v1_listener session_listener = {
    .buffer_size = session_buffer_size,
    .shm_format = session_shm_format,
    .dmabuf_device = session_dmabuf_device,
    .dmabuf_format = session_dmabuf_format,
    .done = session_done,
    .stopped = session_stopped,
};

typedef struct {
    int ready;
    int failed;
    uint32_t fail_reason;
    uint32_t transform;
    int destroyed;
} FrameState;

static void frame_transform(void *data, struct ext_image_copy_capture_frame_v1 *f, uint32_t transform) {
    (void)f;
    FrameState *st = data;
    st->transform = transform;
}
static void frame_damage(void *data, struct ext_image_copy_capture_frame_v1 *f, int32_t x, int32_t y, int32_t w, int32_t h) {
    (void)data; (void)f; (void)x; (void)y; (void)w; (void)h;
}
static void frame_presentation_time(void *data, struct ext_image_copy_capture_frame_v1 *f, uint32_t a, uint32_t b, uint32_t c) {
    (void)data; (void)f; (void)a; (void)b; (void)c;
}
static void frame_ready(void *data, struct ext_image_copy_capture_frame_v1 *f) {
    (void)f;
    FrameState *st = data;
    st->ready = 1;
}
static void frame_failed(void *data, struct ext_image_copy_capture_frame_v1 *f, uint32_t reason) {
    (void)f;
    FrameState *st = data;
    st->failed = 1;
    st->fail_reason = reason;
}
static const struct ext_image_copy_capture_frame_v1_listener frame_listener = {
    .transform = frame_transform,
    .damage = frame_damage,
    .presentation_time = frame_presentation_time,
    .ready = frame_ready,
    .failed = frame_failed,
};

typedef struct {
    int released;
} BufferState;

static void buffer_release(void *data, struct wl_buffer *b) {
    (void)b;
    BufferState *bs = data;
    bs->released = 1;
}
static const struct wl_buffer_listener buffer_listener = {
    .release = buffer_release,
};

static int create_shm_fd(size_t size) {
    int fd = memfd_create("cua-wl-capture", MFD_CLOEXEC);
    if (fd >= 0) {
        if (ftruncate(fd, (off_t)size) == 0) return fd;
        close(fd);
    }
    char tmpl[] = "/tmp/cua-wl-shm-XXXXXX";
    fd = mkstemp(tmpl);
    if (fd < 0) return -1;
    unlink(tmpl);
    if (ftruncate(fd, (off_t)size) != 0) {
        close(fd);
        return -1;
    }
    return fd;
}

static void print_error(const char *fmt, ...) {
    char buf[1024];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(buf, sizeof buf, fmt, ap);
    va_end(ap);
    fputs("{\"ok\":false,\"error\":", stdout);
    json_string(stdout, buf);
    fputs("}\n", stdout);
    fflush(stdout);
}

static int do_capture(App *app, struct ext_image_capture_source_v1 *source, const char *out_path, uint32_t options) {
    if (!app->capture_mgr || !app->shm) {
        print_error("Wayland image capture is not supported by this compositor");
        return 0;
    }
    SessionState ss;
    memset(&ss, 0, sizeof ss);
    struct ext_image_copy_capture_session_v1 *session =
        ext_image_copy_capture_manager_v1_create_session(app->capture_mgr, source, options);
    if (!session) {
        print_error("could not create capture session");
        return 0;
    }
    ext_image_copy_capture_session_v1_add_listener(session, &session_listener, &ss);
    {
        int64_t deadline = monotonic_ms() + 1500;
        while (!ss.done && !ss.stopped && monotonic_ms() < deadline) {
            if (wl_display_dispatch_pending(app->dpy) < 0) break;
            if (ss.done || ss.stopped) break;
            if (wl_display_flush(app->dpy) < 0 && errno != EAGAIN) break;
            struct pollfd pfd = {.fd = wl_display_get_fd(app->dpy), .events = POLLIN, .revents = 0};
            int pr = poll(&pfd, 1, 20);
            if (pr > 0 && (pfd.revents & POLLIN)) {
                if (wl_display_dispatch(app->dpy) < 0) break;
            } else if (pr > 0 && (pfd.revents & (POLLERR | POLLHUP))) {
                break;
            }
        }
    }
    if (!ss.done || !ss.has_size || ss.width == 0 || ss.height == 0) {
        ext_image_copy_capture_session_v1_destroy(session);
        print_error("capture session failed to provide buffer constraints");
        return 0;
    }
    uint32_t format = 0;
    const char *fmt_name = NULL;
    if (ss.have_xrgb) { format = WL_SHM_FORMAT_XRGB8888; fmt_name = "bgrx"; }
    else if (ss.have_argb) { format = WL_SHM_FORMAT_ARGB8888; fmt_name = "bgra"; }
    else if (ss.have_xbgr) { format = WL_SHM_FORMAT_XBGR8888; fmt_name = "rgbx"; }
    else if (ss.have_abgr) { format = WL_SHM_FORMAT_ABGR8888; fmt_name = "rgba"; }
    else {
        ext_image_copy_capture_session_v1_destroy(session);
        print_error("capture session offers no supported shm format");
        return 0;
    }
    uint32_t w = ss.width, h = ss.height;
    size_t stride = (size_t)w * 4;
    size_t size = stride * h;
    int fd = create_shm_fd(size);
    if (fd < 0) {
        ext_image_copy_capture_session_v1_destroy(session);
        print_error("could not allocate shared memory buffer: %s", strerror(errno));
        return 0;
    }
    void *map = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (map == MAP_FAILED) {
        close(fd);
        ext_image_copy_capture_session_v1_destroy(session);
        print_error("mmap failed: %s", strerror(errno));
        return 0;
    }
    struct wl_shm_pool *pool = wl_shm_create_pool(app->shm, fd, (int32_t)size);
    struct wl_buffer *buffer = wl_shm_pool_create_buffer(pool, 0, (int32_t)w, (int32_t)h, (int32_t)stride, format);
    BufferState bs = {0};
    wl_buffer_add_listener(buffer, &buffer_listener, &bs);

    FrameState fs;
    memset(&fs, 0, sizeof fs);
    struct ext_image_copy_capture_frame_v1 *frame =
        ext_image_copy_capture_session_v1_create_frame(session);
    ext_image_copy_capture_frame_v1_add_listener(frame, &frame_listener, &fs);
    ext_image_copy_capture_frame_v1_attach_buffer(frame, buffer);
    ext_image_copy_capture_frame_v1_damage_buffer(frame, 0, 0, (int32_t)w, (int32_t)h);
    ext_image_copy_capture_frame_v1_capture(frame);

    {
        int64_t deadline = monotonic_ms() + 2000;
        while (!fs.ready && !fs.failed && monotonic_ms() < deadline) {
            if (wl_display_dispatch_pending(app->dpy) < 0) break;
            if (fs.ready || fs.failed) break;
            if (wl_display_flush(app->dpy) < 0 && errno != EAGAIN) break;
            struct pollfd pfd = {.fd = wl_display_get_fd(app->dpy), .events = POLLIN, .revents = 0};
            int pr = poll(&pfd, 1, 20);
            if (pr > 0 && (pfd.revents & POLLIN)) {
                if (wl_display_dispatch(app->dpy) < 0) break;
            } else if (pr > 0 && (pfd.revents & (POLLERR | POLLHUP))) {
                break;
            }
        }
    }
    if (!fs.ready) {
        ext_image_copy_capture_frame_v1_destroy(frame);
        wl_buffer_destroy(buffer);
        wl_shm_pool_destroy(pool);
        munmap(map, size);
        close(fd);
        ext_image_copy_capture_session_v1_destroy(session);
        if (fs.failed) print_error("capture failed (reason=%u)", fs.fail_reason);
        else print_error("capture timed out");
        return 0;
    }

    int ok = 1;
    char errbuf[256] = "";
    int out_fd = open(out_path, O_WRONLY | O_CREAT | O_TRUNC, 0600);
    if (out_fd < 0) {
        ok = 0;
        snprintf(errbuf, sizeof errbuf, "could not write capture file: %s", strerror(errno));
    } else {
        size_t off = 0;
        while (off < size) {
            ssize_t n = write(out_fd, (char *)map + off, size - off);
            if (n < 0) {
                if (errno == EINTR) continue;
                ok = 0;
                snprintf(errbuf, sizeof errbuf, "write failed: %s", strerror(errno));
                break;
            }
            off += (size_t)n;
        }
        close(out_fd);
    }

    // The wl_buffer.release request is unused for image-copy-capture buffers;
    // clean up directly after copying the pixels out.
    ext_image_copy_capture_frame_v1_destroy(frame);
    wl_buffer_destroy(buffer);
    wl_shm_pool_destroy(pool);
    munmap(map, size);
    close(fd);
    ext_image_copy_capture_session_v1_destroy(session);

    if (!ok) {
        print_error("%s", errbuf);
        return 0;
    }

    printf("{\"ok\":true,\"width\":%u,\"height\":%u,\"stride\":%zu,\"format\":\"%s\",\"transform\":%u,\"path\":",
           w, h, stride, fmt_name, fs.transform);
    json_string(stdout, out_path);
    printf("}\n");
    fflush(stdout);
    return 0;
}

static void cmd_capture_output(App *app, const char *name, const char *path) {
    app_refresh(app);
    Output *o = find_output_by_name(app, name);
    if (!o) {
        print_error("unknown output '%s'", name);
        return;
    }
    if (!app->output_source_mgr) {
        print_error("compositor lacks ext_output_image_capture_source_manager_v1");
        return;
    }
    struct ext_image_capture_source_v1 *src =
        ext_output_image_capture_source_manager_v1_create_source(app->output_source_mgr, o->wl);
    do_capture(app, src, path, 0);
    ext_image_capture_source_v1_destroy(src);
}

static void cmd_capture_output_cursor(App *app, const char *name, const char *path) {
    app_refresh(app);
    Output *o = find_output_by_name(app, name);
    if (!o) { print_error("unknown output '%s'", name); return; }
    if (!app->output_source_mgr) { print_error("compositor lacks ext_output_image_capture_source_manager_v1"); return; }
    struct ext_image_capture_source_v1 *src = ext_output_image_capture_source_manager_v1_create_source(app->output_source_mgr, o->wl);
    do_capture(app, src, path, 1);
    ext_image_capture_source_v1_destroy(src);
}

static void cmd_capture_toplevel(App *app, uint64_t wid, const char *path) {
    app_refresh(app);
    Toplevel *t = toplevel_by_wid(app, wid);
    if (!t) {
        print_error("unknown toplevel %" PRIu64, wid);
        return;
    }
    if (!app->toplevel_source_mgr) {
        print_error("compositor lacks ext_foreign_toplevel_image_capture_source_manager_v1");
        return;
    }
    struct ext_image_capture_source_v1 *src =
        ext_foreign_toplevel_image_capture_source_manager_v1_create_source(app->toplevel_source_mgr, t->foreign);
    do_capture(app, src, path, 0);
    ext_image_capture_source_v1_destroy(src);
}

// ---------------------------------------------------------------------------
// Listing
// ---------------------------------------------------------------------------

static void print_state_list(const Toplevel *t) {
    static const char *names[] = {"maximized", "minimized", "activated", "fullscreen", "sticky"};
    fputc('[', stdout);
    int first = 1;
    for (int i = 0; i < 5; i++) {
        if (!t->state[i]) continue;
        if (!first) fputc(',', stdout);
        json_string(stdout, names[i]);
        first = 0;
    }
    fputc(']', stdout);
}

static void cmd_list(App *app) {
    app_refresh(app);
    fputs("{\"ok\":true,\"features\":{", stdout);
    printf("\"toplevel_info\":%s,", app->toplevel_info ? "true" : "false");
    printf("\"toplevel_manager\":%s,", app->toplevel_manager ? "true" : "false");
    printf("\"image_copy_capture\":%s,", app->capture_mgr ? "true" : "false");
    printf("\"output_capture\":%s,", app->output_source_mgr ? "true" : "false");
    printf("\"toplevel_capture\":%s", app->toplevel_source_mgr ? "true" : "false");
    fputs("},\"outputs\":[", stdout);
    for (int i = 0; i < app->n_outputs; i++) {
        Output *o = &app->outputs[i];
        if (i) fputc(',', stdout);
        fputs("{\"name\":", stdout);
        json_string(stdout, o->name);
        fputs(",\"description\":", stdout);
        json_string(stdout, o->description);
        printf(",\"x\":%d,\"y\":%d,\"width\":%d,\"height\":%d,\"scale\":%d,\"transform\":%d",
               o->x, o->y, o->width, o->height, o->scale, o->transform);
        printf(",\"make\":");
        json_string(stdout, o->make);
        printf(",\"model\":");
        json_string(stdout, o->model);
        printf(",\"global\":%u}", o->global_name);
    }
    fputs("],\"toplevels\":[", stdout);
    int first = 1;
    for (int i = 0; i < app->n_toplevels; i++) {
        Toplevel *t = &app->toplevels[i];
        if (!t->in_use || t->closed) continue;
        if (!first) fputc(',', stdout);
        first = 0;
        uint64_t wid = toplevel_wid(t);
        int gx = t->rel_x, gy = t->rel_y;
        const char *out_name = "";
        int out_x = 0, out_y = 0;
        if (t->geom_output) {
            Output *o = find_output_by_wl(app, t->geom_output);
            if (o) {
                out_name = o->name;
                out_x = o->x;
                out_y = o->y;
                gx = o->x + t->rel_x;
                gy = o->y + t->rel_y;
            }
        }
        printf("{\"id\":%" PRIu64 ",\"identifier\":", wid);
        json_string(stdout, t->identifier);
        printf(",\"title\":");
        json_string(stdout, t->title);
        printf(",\"app_id\":");
        json_string(stdout, t->app_id);
        printf(",\"output\":");
        json_string(stdout, out_name);
        printf(",\"out_x\":%d,\"out_y\":%d,\"rel_x\":%d,\"rel_y\":%d", out_x, out_y, t->rel_x, t->rel_y);
        printf(",\"x\":%d,\"y\":%d,\"width\":%d,\"height\":%d", gx, gy, t->geom_w, t->geom_h);
        printf(",\"has_geometry\":%s,\"states\":", t->has_geometry ? "true" : "false");
        print_state_list(t);
        fputs("}", stdout);
    }
    fputs("],\"cursor\":", stdout);
    {
        int found = 0;
        for (int i = 0; i < app->n_outputs; i++) {
            Output *o = &app->outputs[i];
            if (o->cursor_valid) {
                double sc = o->scale > 0 ? (double)o->scale : 1.0;
                int gx = o->x + (int)(o->cursor_x / sc);
                int gy = o->y + (int)(o->cursor_y / sc);
                printf("{\"x\":%d,\"y\":%d,\"output\":", gx, gy);
                json_string(stdout, o->name);
                fputs("}", stdout);
                found = 1;
                break;
            }
        }
        if (!found) fputs("null", stdout);
    }
    fputs("}\n", stdout);
    fflush(stdout);
}

// ---------------------------------------------------------------------------
// Actions
// ---------------------------------------------------------------------------

static void cmd_action(App *app, const char *action, uint64_t wid) {
    app_refresh(app);
    Toplevel *t = toplevel_by_wid(app, wid);
    if (!t) {
        print_error("unknown toplevel %" PRIu64, wid);
        return;
    }
    if (!t->cosmic || !app->toplevel_manager) {
        print_error("compositor lacks cosmic toplevel management");
        return;
    }
    struct zcosmic_toplevel_manager_v1 *m = app->toplevel_manager;
    if (strcmp(action, "close") == 0) {
        zcosmic_toplevel_manager_v1_close(m, t->cosmic);
    } else if (strcmp(action, "activate") == 0) {
        if (!app->seat) {
            print_error("no wl_seat available");
            return;
        }
        zcosmic_toplevel_manager_v1_activate(m, t->cosmic, app->seat);
    } else if (strcmp(action, "minimize") == 0) {
        zcosmic_toplevel_manager_v1_set_minimized(m, t->cosmic);
    } else if (strcmp(action, "unminimize") == 0) {
        zcosmic_toplevel_manager_v1_unset_minimized(m, t->cosmic);
    } else if (strcmp(action, "maximize") == 0) {
        zcosmic_toplevel_manager_v1_set_maximized(m, t->cosmic);
    } else if (strcmp(action, "unmaximize") == 0) {
        zcosmic_toplevel_manager_v1_unset_maximized(m, t->cosmic);
    } else if (strcmp(action, "fullscreen") == 0) {
        zcosmic_toplevel_manager_v1_set_fullscreen(m, t->cosmic, NULL);
    } else if (strcmp(action, "unfullscreen") == 0) {
        zcosmic_toplevel_manager_v1_unset_fullscreen(m, t->cosmic);
    } else {
        print_error("unknown action '%s'", action);
        return;
    }
    wl_display_roundtrip(app->dpy);
    fputs("{\"ok\":true}\n", stdout);
    fflush(stdout);
}

// ---------------------------------------------------------------------------
// Main
// ---------------------------------------------------------------------------

int main(int argc, char **argv) {
    App app;
    if (app_init(&app) != 0) return 1;
    if (argc > 1 && strcmp(argv[1], "probe") == 0) {
        cmd_list(&app);
        app_finish(&app);
        return 0;
    }
    char *line = NULL;
    size_t cap = 0;
    ssize_t n;
    while ((n = getline(&line, &cap, stdin)) >= 0) {
        while (n > 0 && (line[n - 1] == '\n' || line[n - 1] == '\r')) line[--n] = '\0';
        if (n == 0) continue;
        char *save = NULL;
        char *cmd = strtok_r(line, " \t", &save);
        if (!cmd) continue;
        if (strcmp(cmd, "list") == 0) {
            cmd_list(&app);
        } else if (strcmp(cmd, "capture_output") == 0) {
            char *name = strtok_r(NULL, " \t", &save);
            char *path = strtok_r(NULL, "", &save);
            if (!name || !path) {
                print_error("usage: capture_output <name> <path>");
            } else {
                // trim leading spaces in path
                while (*path == ' ' || *path == '\t') path++;
                cmd_capture_output(&app, name, path);
            }
        } else if (strcmp(cmd, "capture_output_cursor") == 0) {
            char *name = strtok_r(NULL, " \t", &save);
            char *path = strtok_r(NULL, "", &save);
            if (!name || !path) { print_error("usage: capture_output_cursor <name> <path>"); }
            else { while (*path == ' ' || *path == '\t') path++; cmd_capture_output_cursor(&app, name, path); }
        } else if (strcmp(cmd, "capture_toplevel") == 0) {
            char *ids = strtok_r(NULL, " \t", &save);
            char *path = strtok_r(NULL, "", &save);
            if (!ids || !path) {
                print_error("usage: capture_toplevel <id> <path>");
            } else {
                while (*path == ' ' || *path == '\t') path++;
                uint64_t wid = strtoull(ids, NULL, 10);
                cmd_capture_toplevel(&app, wid, path);
            }
        } else if (strcmp(cmd, "activate") == 0 || strcmp(cmd, "close") == 0 ||
                   strcmp(cmd, "minimize") == 0 || strcmp(cmd, "unminimize") == 0 ||
                   strcmp(cmd, "maximize") == 0 || strcmp(cmd, "unmaximize") == 0 ||
                   strcmp(cmd, "fullscreen") == 0 || strcmp(cmd, "unfullscreen") == 0) {
            char *ids = strtok_r(NULL, " \t", &save);
            if (!ids) {
                print_error("missing toplevel id");
            } else {
                cmd_action(&app, cmd, strtoull(ids, NULL, 10));
            }
        } else if (strcmp(cmd, "quit") == 0) {
            break;
        } else {
            print_error("unknown command '%s'", cmd);
        }
    }
    free(line);
    app_finish(&app);
    return 0;
}
