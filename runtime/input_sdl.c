// The SDL3 back end of the keyboard and the mouse (input_wsys.h; input.c merges them with the gamepad): SDL scancodes to
// the key ids of input_map.h, the mouse camera's relative motion and the cursor capture (SDL's relative mouse mode).
// Key and button state comes from the window's events (window thread) and is read by any thread. Keys and their map:
// docs/controls.md.
//
// The capture follows the Win32 back end's rules (input_win.c): captured while the window has the focus, the mouse
// camera is on and no text entry or menu is open; Esc releases it until a click in the window (and closing the menu
// opened by that Esc gives it back); losing the focus releases it until the window has the focus again.
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include <SDL3/SDL.h>

#include "android_bridge.h"
#include "cfg.h"
#include "host.h"
#include "input.h"
#include "input_map.h"
#include "input_sdl.h"
#include "input_wsys.h"
#include "ui/menu.h"
#include "platform/platform.h"

static SDL_Window *win;
static volatile uint8_t key_held[KEY_COUNT];
static volatile int32_t esc_held, f8_held, focused;
static volatile int32_t mouse_dx, mouse_dy;   // relative motion since the last ikb_mouse_take, whole counts
static float rem_x, rem_y;                    // window thread: the fractions SDL reported beyond them
static volatile int32_t captured;             // relative mouse mode is on
enum { CUR_REL = 1, CUR_ESC = 2 };            // as input_win.c: released by Esc or a click elsewhere; by Esc
static volatile int32_t cur_rel, cur_suspend, cur_pending;
static uint32_t wake_event;                   // SDL_RegisterEvents: wakes the window thread for a cursor change

// SDL scancode of a key id, 0 for an id without a key (the mouse buttons).
static SDL_Scancode key_sc(int key) {
    if (key >= KEY_A && key <= KEY_Z) return (SDL_Scancode)(SDL_SCANCODE_A + (key - KEY_A));
    if (key >= KEY_1 && key <= KEY_9) return (SDL_Scancode)(SDL_SCANCODE_1 + (key - KEY_1));
    if (key >= KEY_NUM1 && key <= KEY_NUM9) return (SDL_Scancode)(SDL_SCANCODE_KP_1 + (key - KEY_NUM1));
    switch (key) {
    case KEY_0: return SDL_SCANCODE_0;
    case KEY_NUM0: return SDL_SCANCODE_KP_0;
    case KEY_SPACE: return SDL_SCANCODE_SPACE;
    case KEY_TAB: return SDL_SCANCODE_TAB;
    case KEY_LSHIFT: return SDL_SCANCODE_LSHIFT;
    case KEY_LCTRL: return SDL_SCANCODE_LCTRL;
    case KEY_UP: return SDL_SCANCODE_UP;
    case KEY_DOWN: return SDL_SCANCODE_DOWN;
    case KEY_LEFT: return SDL_SCANCODE_LEFT;
    case KEY_RIGHT: return SDL_SCANCODE_RIGHT;
    case KEY_ENTER: return SDL_SCANCODE_RETURN;
    case KEY_BACKSPACE: return SDL_SCANCODE_BACKSPACE;
    case KEY_RSHIFT: return SDL_SCANCODE_RSHIFT;
    case KEY_RCTRL: return SDL_SCANCODE_RCTRL;
    case KEY_LALT: return SDL_SCANCODE_LALT;
    case KEY_CAPSLOCK: return SDL_SCANCODE_CAPSLOCK;
    case KEY_INSERT: return SDL_SCANCODE_INSERT;
    case KEY_DELETE: return SDL_SCANCODE_DELETE;
    case KEY_HOME: return SDL_SCANCODE_HOME;
    case KEY_END: return SDL_SCANCODE_END;
    case KEY_PAGEUP: return SDL_SCANCODE_PAGEUP;
    case KEY_PAGEDOWN: return SDL_SCANCODE_PAGEDOWN;
    case KEY_F2: return SDL_SCANCODE_F2;
    case KEY_F3: return SDL_SCANCODE_F3;
    case KEY_F4: return SDL_SCANCODE_F4;
    case KEY_F5: return SDL_SCANCODE_F5;
    case KEY_F6: return SDL_SCANCODE_F6;
    case KEY_F7: return SDL_SCANCODE_F7;
    case KEY_F9: return SDL_SCANCODE_F9;
    case KEY_F12: return SDL_SCANCODE_F12;
    case KEY_NUM_ADD: return SDL_SCANCODE_KP_PLUS;
    case KEY_NUM_SUB: return SDL_SCANCODE_KP_MINUS;
    case KEY_NUM_MUL: return SDL_SCANCODE_KP_MULTIPLY;
    case KEY_NUM_DIV: return SDL_SCANCODE_KP_DIVIDE;
    case KEY_NUM_DECIMAL: return SDL_SCANCODE_KP_PERIOD;
    case KEY_MINUS: return SDL_SCANCODE_MINUS;
    case KEY_EQUALS: return SDL_SCANCODE_EQUALS;
    case KEY_LBRACKET: return SDL_SCANCODE_LEFTBRACKET;
    case KEY_RBRACKET: return SDL_SCANCODE_RIGHTBRACKET;
    case KEY_SEMICOLON: return SDL_SCANCODE_SEMICOLON;
    case KEY_APOSTROPHE: return SDL_SCANCODE_APOSTROPHE;
    case KEY_COMMA: return SDL_SCANCODE_COMMA;
    case KEY_PERIOD: return SDL_SCANCODE_PERIOD;
    case KEY_SLASH: return SDL_SCANCODE_SLASH;
    case KEY_BACKSLASH: return SDL_SCANCODE_BACKSLASH;
    case KEY_GRAVE: return SDL_SCANCODE_GRAVE;
    }
    return SDL_SCANCODE_UNKNOWN;
}

// The key id of a scancode (the inverse of key_sc, built on first use), 0 for none.
static int key_of_sc(SDL_Scancode sc) {
    static uint8_t map[SDL_SCANCODE_COUNT];
    static int built;
    if (!built) {
        for (int k = 1; k < KEY_COUNT; k++) {
            SDL_Scancode s = key_sc(k);
            if (s != SDL_SCANCODE_UNKNOWN) map[s] = (uint8_t)k;
        }
        built = 1;
    }
    return sc > 0 && sc < SDL_SCANCODE_COUNT ? map[sc] : 0;
}

static int mouse_key(uint8_t button) {
    switch (button) {
    case SDL_BUTTON_LEFT: return KEY_MOUSE_L;
    case SDL_BUTTON_RIGHT: return KEY_MOUSE_R;
    case SDL_BUTTON_MIDDLE: return KEY_MOUSE_M;
    case SDL_BUTTON_X1: return KEY_MOUSE_X1;
    case SDL_BUTTON_X2: return KEY_MOUSE_X2;
    }
    return 0;
}

uint32_t input_key_char(int key) {
    if (key < KEY_MINUS || key > KEY_GRAVE) return 0;
    SDL_Keycode k = SDL_GetKeyFromScancode(key_sc(key), SDL_KMOD_NONE, false);
    return k & SDLK_SCANCODE_MASK ? 0 : (uint32_t)k;   // a keycode with the mask bit names no character
}

int input_flight_key(void) { return focused && f8_held; }

// ---- the cursor (window thread)
static void cursor_apply(void) {
    __atomic_store_n(&cur_pending, 0, __ATOMIC_RELAXED);
    if (!win) return;
    int want = focused && !(cur_rel & CUR_REL) && !cur_suspend && input_cursor_allowed() &&
               !(SDL_GetWindowFlags(win) & SDL_WINDOW_MINIMIZED);
    if (want == captured) return;
    if (!SDL_SetWindowRelativeMouseMode(win, want)) {
        rt_log("input: relative mouse mode %s failed (%s)", want ? "on" : "off", SDL_GetError());
        return;
    }
    plat_xchg32(&mouse_dx, 0);
    plat_xchg32(&mouse_dy, 0);
    rem_x = rem_y = 0;
    plat_xchg32(&captured, want);
}

// Any thread: the window thread applies the change at its next event.
void ikb_cursor_update(void) {
    plat_xchg32(&cur_pending, 1);
    if (wake_event) {
        SDL_Event e = {.user = {.type = wake_event}};
        SDL_PushEvent(&e);
    }
}

void input_cursor_suspend(int on) {
    plat_xchg32(&cur_suspend, on != 0);
    ikb_cursor_update();
}

int input_cursor_released(void) { return (cur_rel & CUR_REL) != 0; }

void ikb_menu_closed(void) {
    int32_t o = cur_rel;
    if (o & CUR_ESC) plat_cas32(&cur_rel, 0, o);
}

void input_sdl_window(SDL_Window *w) {
    win = w;
    wake_event = SDL_RegisterEvents(1);
    plat_xchg32(&focused, (SDL_GetWindowFlags(w) & SDL_WINDOW_INPUT_FOCUS) != 0);
    cursor_apply();
}

void input_sdl_idle(void) {
    if (cur_pending) cursor_apply();
}

#ifdef __ANDROID__
static void touch_event(const SDL_Event *e);
#endif

void input_sdl_event(const SDL_Event *e) {
    switch (e->type) {
    case SDL_EVENT_KEY_DOWN:
    case SDL_EVENT_KEY_UP: {
        int down = e->type == SDL_EVENT_KEY_DOWN;
        if (e->key.scancode == SDL_SCANCODE_ESCAPE) {
            plat_xchg32(&esc_held, down);
            // Esc is unbound in the game layout: it releases the cursor and opens the menu (ui/menu_sdl.cpp)
            if (down && !e->key.repeat && !(cur_rel & CUR_REL)) plat_xchg32(&cur_rel, CUR_REL | CUR_ESC);
        }
        if (e->key.scancode == SDL_SCANCODE_F8) plat_xchg32(&f8_held, down);
        int k = key_of_sc(e->key.scancode);
        if (k) key_held[k] = (uint8_t)down;
        break;
    }
    case SDL_EVENT_MOUSE_BUTTON_DOWN:
    case SDL_EVENT_MOUSE_BUTTON_UP: {
        int down = e->type == SDL_EVENT_MOUSE_BUTTON_DOWN;
        int k = mouse_key(e->button.button);
        if (k) key_held[k] = (uint8_t)down;
        if (down && (cur_rel & CUR_REL)) plat_xchg32(&cur_rel, 0);   // a click in the window captures again
        break;
    }
    case SDL_EVENT_MOUSE_MOTION:
        if (captured) {
            rem_x += e->motion.xrel;
            rem_y += e->motion.yrel;
            int32_t dx = (int32_t)rem_x, dy = (int32_t)rem_y;
            rem_x -= (float)dx, rem_y -= (float)dy;
            if (dx) plat_add32(&mouse_dx, dx);
            if (dy) plat_add32(&mouse_dy, dy);
        }
        break;
    case SDL_EVENT_WINDOW_FOCUS_GAINED:
        plat_xchg32(&focused, 1);
        break;
    case SDL_EVENT_WINDOW_FOCUS_LOST:
        plat_xchg32(&focused, 0);
        plat_xchg32(&cur_rel, 0);   // coming back (Alt+Tab) captures again
        memset((void *)key_held, 0, sizeof key_held);   // the key-ups go elsewhere
        plat_xchg32(&esc_held, 0);
        plat_xchg32(&f8_held, 0);
        break;
    }
#ifdef __ANDROID__
    touch_event(e);
#endif
    cursor_apply();
}

// ---- input_wsys.h
int ikb_foreground(void) { return focused != 0; }
int ikb_down(int key) { return key > 0 && key < KEY_COUNT && key_held[key]; }
int ikb_escape(void) { return esc_held != 0; }
int ikb_captured(void) { return captured != 0; }

void ikb_mouse_take(int32_t *dx, int32_t *dy) {
    *dx = plat_xchg32(&mouse_dx, 0);
    *dy = plat_xchg32(&mouse_dy, 0);
}

#ifdef __ANDROID__
// ---- Android on-screen touch gamepad + layout editor
enum { TOUCH_MAX_FINGERS = 10, TOUCH_CTL_MAX = 17 };
typedef struct { SDL_FingerID id; int idx; float x, y; float down_x, down_y; int float_origin; } TouchFinger;
static TouchFinger tfingers[TOUCH_MAX_FINGERS];
static volatile uint64_t touch_buttons_held;
static volatile int32_t touch_lx, touch_ly, touch_rx, touch_ry;
static PlatMutex touch_lock = PLAT_MUTEX_INIT;
static volatile int touch_editing;
static int touch_drag_idx = -1;
static SDL_FingerID touch_drag_finger;
static float touch_custom_xy[TOUCH_CTL_MAX][2];
static int touch_custom_loaded;

int input_sdl_touch_enabled(void) {
    const char *v = cfg_get("TOTK_TOUCH_OVERLAY");
    return !v || !*v || strcmp(v, "0") != 0;
}

int input_sdl_touch_opacity(void) {
    const char *v = cfg_get("TOTK_TOUCH_OPACITY");
    int o = v && *v ? atoi(v) : 60;
    if (o < 10) o = 10;
    if (o > 100) o = 100;
    return o;
}

int input_sdl_touch_editing(void) {
    return __atomic_load_n(&touch_editing, __ATOMIC_RELAXED);
}

void input_sdl_touch_set_editing(int on) {
    __atomic_store_n(&touch_editing, on ? 1 : 0, __ATOMIC_RELAXED);
    touch_drag_idx = -1;
    touch_drag_finger = 0;
}

static void touch_layout_path(char *buf, size_t n) {
    const char *dir = plat_android_data_dir();
    snprintf(buf, n, "%s/touch_layout.ini", (dir && *dir) ? dir : ".");
}

static void touch_layout_load_once(void) {
    if (touch_custom_loaded) return;
    touch_custom_loaded = 1;
    for (int i = 0; i < TOUCH_CTL_MAX; i++) touch_custom_xy[i][0] = touch_custom_xy[i][1] = -1.0f;
    char path[PLAT_PATH_MAX * 2];
    touch_layout_path(path, sizeof path);
    FILE *f = fopen(path, "r");
    if (!f) return;
    int idx = 0;
    float nx = 0, ny = 0;
    while (fscanf(f, "%d=%f,%f\n", &idx, &nx, &ny) == 3) {
        if (idx >= 0 && idx < TOUCH_CTL_MAX && nx >= 0.02f && nx <= 0.98f && ny >= 0.02f && ny <= 0.98f) {
            touch_custom_xy[idx][0] = nx;
            touch_custom_xy[idx][1] = ny;
        }
    }
    fclose(f);
}

static void touch_layout_save(void) {
    char path[PLAT_PATH_MAX * 2];
    touch_layout_path(path, sizeof path);
    FILE *f = fopen(path, "w");
    if (!f) return;
    for (int i = 0; i < TOUCH_CTL_MAX; i++) {
        if (touch_custom_xy[i][0] >= 0.0f && touch_custom_xy[i][1] >= 0.0f)
            fprintf(f, "%d=%.4f,%.4f\n", i, touch_custom_xy[i][0], touch_custom_xy[i][1]);
    }
    fclose(f);
}

void input_sdl_touch_reset_layout(void) {
    plat_mutex_lock(&touch_lock);
    touch_custom_loaded = 1;
    for (int i = 0; i < TOUCH_CTL_MAX; i++) touch_custom_xy[i][0] = touch_custom_xy[i][1] = -1.0f;
    char path[PLAT_PATH_MAX * 2];
    touch_layout_path(path, sizeof path);
    remove(path);
    plat_mutex_unlock(&touch_lock);
}

int input_sdl_touch_layout(float w, float h, TouchControl *out, int max) {
    touch_layout_load_once();
    float u = h < w ? h : w;
    float br = u * 0.055f, sr = u * 0.115f, dr = u * 0.044f;
    float dpad_x = w * 0.24f, dpad_y = h * 0.79f, dpad_d = u * 0.088f;
    float face_x = w * 0.86f, face_y = h * 0.50f, face_d = u * 0.105f;
    TouchControl list[] = {
        {1, 0, w * 0.13f, h * 0.56f, sr, "L"},
        {2, 0, w * 0.72f, h * 0.76f, sr, "R"},
        {0, B_A, face_x + face_d, face_y, br, "A"},
        {0, B_B, face_x, face_y + face_d, br, "B"},
        {0, B_X, face_x, face_y - face_d, br, "X"},
        {0, B_Y, face_x - face_d, face_y, br, "Y"},
        {0, B_LEFT, dpad_x - dpad_d, dpad_y, dr, "<"},
        {0, B_RIGHT, dpad_x + dpad_d, dpad_y, dr, ">"},
        {0, B_UP, dpad_x, dpad_y - dpad_d, dr, "^"},
        {0, B_DOWN, dpad_x, dpad_y + dpad_d, dr, "v"},
        {0, B_ZL, w * 0.08f, h * 0.14f, br, "ZL"},
        {0, B_L, w * 0.08f, h * 0.28f, br, "L"},
        {0, B_ZR, w * 0.92f, h * 0.14f, br, "ZR"},
        {0, B_R, w * 0.92f, h * 0.28f, br, "R"},
        {0, B_MINUS, w * 0.42f, h * 0.90f, dr, "-"},
        {0, B_PLUS, w * 0.58f, h * 0.90f, dr, "+"},
        {3, 0, w * 0.50f, h * 0.08f, dr, "MENU"},
    };
    int n = (int)(sizeof list / sizeof *list);
    for (int i = 0; i < n && i < TOUCH_CTL_MAX; i++) {
        if (touch_custom_xy[i][0] >= 0.0f && touch_custom_xy[i][1] >= 0.0f) {
            list[i].x = touch_custom_xy[i][0] * w;
            list[i].y = touch_custom_xy[i][1] * h;
        }
    }
    if (n > max) n = max;
    memcpy(out, list, (size_t)n * sizeof *out);
    return n;
}

static void touch_recompute(const TouchControl *ctls, int nctl) {
    uint64_t b = 0;
    int32_t lx = 0, ly = 0, rx = 0, ry = 0;
    for (int i = 0; i < TOUCH_MAX_FINGERS; i++) {
        if (!tfingers[i].id || tfingers[i].idx < 0 || tfingers[i].idx >= nctl) continue;
        const TouchControl *c = &ctls[tfingers[i].idx];
        if (c->kind == 0) {
            b |= 1ull << c->bit;
        } else if (c->kind == 1 || c->kind == 2) {
            float ox = tfingers[i].float_origin ? tfingers[i].down_x : c->x;
            float oy = tfingers[i].float_origin ? tfingers[i].down_y : c->y;
            float dx = tfingers[i].x - ox, dy = tfingers[i].y - oy;
            float dist = sqrtf(dx * dx + dy * dy);
            float scale = dist > c->r ? c->r / dist : 1.0f;
            int32_t sx = (int32_t)(dx * scale / c->r * 32767.0f);
            int32_t sy = (int32_t)(-dy * scale / c->r * 32767.0f);
            if (c->kind == 1) lx = sx, ly = sy;
            else rx = sx, ry = sy;
        }
    }
    __atomic_store_n(&touch_buttons_held, b, __ATOMIC_RELAXED);
    __atomic_store_n(&touch_lx, lx, __ATOMIC_RELAXED);
    __atomic_store_n(&touch_ly, ly, __ATOMIC_RELAXED);
    __atomic_store_n(&touch_rx, rx, __ATOMIC_RELAXED);
    __atomic_store_n(&touch_ry, ry, __ATOMIC_RELAXED);
}

static int touch_hit(const TouchControl *ctls, int nctl, float px, float py, float w, int pad_on, int zone_mode, int *float_origin) {
    *float_origin = 0;
    int best = -1;
    float best_d2 = 1e30f;
    for (int i = 0; i < nctl; i++) {
        if (!pad_on && ctls[i].kind != 3) continue;
        float dx = px - ctls[i].x, dy = py - ctls[i].y;
        float r = ctls[i].r * 1.25f;
        float d2 = dx * dx + dy * dy;
        if (d2 <= r * r && d2 < best_d2) best = i, best_d2 = d2;
    }
    if (best < 0 && pad_on && zone_mode > 0) {
        int stick_kind = zone_mode == 2 ? 2 : (px < w * 0.5f ? 1 : 2);
        for (int i = 0; i < nctl; i++) {
            if (ctls[i].kind == stick_kind) {
                *float_origin = 1;
                return i;
            }
        }
    }
    return best;
}

static void touch_event(const SDL_Event *e) {
    if (!win || menu_is_open() || menu_text_entry_active()) return;
    if (e->type != SDL_EVENT_FINGER_DOWN && e->type != SDL_EVENT_FINGER_MOTION && e->type != SDL_EVENT_FINGER_UP) return;
    int iw = 0, ih = 0;
    SDL_GetWindowSizeInPixels(win, &iw, &ih);
    if (iw <= 0 || ih <= 0) return;
    TouchControl ctls[24];
    int nctl = input_sdl_touch_layout((float)iw, (float)ih, ctls, 24);
    float px = e->tfinger.x * (float)iw, py = e->tfinger.y * (float)ih;

    if (input_sdl_touch_editing()) {
        float u = (float)(ih < iw ? ih : iw);
        if (e->type == SDL_EVENT_FINGER_DOWN && py < (float)ih * 0.14f) {
            if (px >= (float)iw * 0.30f && px <= (float)iw * 0.48f) {
                input_sdl_touch_set_editing(0);
                return;
            }
            if (px >= (float)iw * 0.52f && px <= (float)iw * 0.70f) {
                input_sdl_touch_reset_layout();
                return;
            }
        }
        plat_mutex_lock(&touch_lock);
        if (e->type == SDL_EVENT_FINGER_DOWN && touch_drag_idx < 0) {
            int dummy = 0;
            int idx = touch_hit(ctls, nctl, px, py, (float)iw, 1, 0, &dummy);
            if (idx >= 0) {
                touch_drag_idx = idx;
                touch_drag_finger = e->tfinger.fingerID;
            }
        } else if (e->type == SDL_EVENT_FINGER_MOTION && touch_drag_idx >= 0 && touch_drag_finger == e->tfinger.fingerID) {
            float nx = e->tfinger.x, ny = e->tfinger.y;
            const char *grid = cfg_get("TOTK_TOUCH_GRID");
            if (grid && strcmp(grid, "1") == 0) {
                nx = roundf(nx * 40.0f) / 40.0f;
                ny = roundf(ny * 24.0f) / 24.0f;
            }
            if (nx < 0.03f) nx = 0.03f;
            if (nx > 0.97f) nx = 0.97f;
            if (ny < 0.04f) ny = 0.04f;
            if (ny > 0.96f) ny = 0.96f;
            touch_custom_xy[touch_drag_idx][0] = nx;
            touch_custom_xy[touch_drag_idx][1] = ny;
        } else if (e->type == SDL_EVENT_FINGER_UP && touch_drag_finger == e->tfinger.fingerID) {
            touch_drag_idx = -1;
            touch_drag_finger = 0;
            touch_layout_save();
        }
        plat_mutex_unlock(&touch_lock);
        (void)u;
        return;
    }

    int pad_on = input_sdl_touch_enabled();
    const char *zone = cfg_get("TOTK_TOUCH_STICK_ZONE");
    int zone_mode = (zone && strcmp(zone, "right_anywhere") == 0) ? 2 : (zone && strcmp(zone, "halves") == 0) ? 1 : 0;
    const char *hap = cfg_get("TOTK_TOUCH_HAPTICS");
    int haptics = !hap || !*hap || strcmp(hap, "0") != 0;
    int toggle = 0, tapped = 0;
    plat_mutex_lock(&touch_lock);
    if (e->type == SDL_EVENT_FINGER_DOWN) {
        int float_orig = 0;
        int idx = touch_hit(ctls, nctl, px, py, (float)iw, pad_on, zone_mode, &float_orig);
        if (idx >= 0 && ctls[idx].kind == 3) {
            toggle = 1;
            tapped = 1;
        } else if (idx >= 0) {
            tapped = 1;
            for (int i = 0; i < TOUCH_MAX_FINGERS; i++) {
                if (!tfingers[i].id) {
                    tfingers[i] = (TouchFinger){e->tfinger.fingerID, idx, px, py, px, py, float_orig};
                    break;
                }
            }
        }
    } else if (e->type == SDL_EVENT_FINGER_MOTION) {
        for (int i = 0; i < TOUCH_MAX_FINGERS; i++) {
            if (tfingers[i].id == e->tfinger.fingerID) {
                tfingers[i].x = px;
                tfingers[i].y = py;
                break;
            }
        }
    } else {
        for (int i = 0; i < TOUCH_MAX_FINGERS; i++) {
            if (tfingers[i].id == e->tfinger.fingerID) tfingers[i].id = 0;
        }
    }
    touch_recompute(ctls, nctl);
    plat_mutex_unlock(&touch_lock);
    if (tapped && haptics) android_tap_haptic();
    if (toggle) menu_toggle();
}

void input_sdl_touch_poll(uint64_t *buttons, int32_t sl[2], int32_t sr[2],
                          int32_t *lx_out, int32_t *ly_out, int32_t *rx_out, int32_t *ry_out) {
    (void)sl; (void)sr;
    *buttons = __atomic_load_n(&touch_buttons_held, __ATOMIC_RELAXED);
    *lx_out = __atomic_load_n(&touch_lx, __ATOMIC_RELAXED);
    *ly_out = __atomic_load_n(&touch_ly, __ATOMIC_RELAXED);
    *rx_out = __atomic_load_n(&touch_rx, __ATOMIC_RELAXED);
    *ry_out = __atomic_load_n(&touch_ry, __ATOMIC_RELAXED);
}

uint64_t input_sdl_touch_held(void) { return __atomic_load_n(&touch_buttons_held, __ATOMIC_RELAXED); }
#endif
