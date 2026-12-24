#define _GNU_SOURCE
#include <cairo/cairo.h>
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <poll.h>
#include <signal.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>
#include <wayland-client.h>
#include "wlr-layer-shell-unstable-v1-client-protocol.h"

/* Shapes and colors ------------------------------------------------------ */

enum { SHAPE_MARK = 0, SHAPE_ARROW = 1, SHAPE_DRAW = 2, SHAPE_TEXT = 3 };
#define LABEL_MAX 1024
#define MAX_CLIENTS 32
#define CLIENT_BUF 8192

typedef struct Shape {
  int type;
  int color;
  double x, y, x2, y2;
  double pts[128][2];
  int npts;
  char label[LABEL_MAX];
  long long expires_ms; /* 0 = never */
  struct Shape *next;
} Shape;

static Shape *shapes = NULL;
static long long default_ttl_ms = 0;
static int dirty_flag = 0;
static int quit_flag = 0;
static volatile sig_atomic_t g_stop = 0;
static long long last_activity_ms = 0;
static long long idle_seconds = 900;

static long long now_ms(void) {
  struct timespec ts;
  clock_gettime(CLOCK_MONOTONIC, &ts);
  return (long long)ts.tv_sec * 1000LL + (long long)(ts.tv_nsec / 1000000L);
}

static void on_signal(int sig) {
  (void)sig;
  g_stop = 1;
}

static void die(const char *msg) {
  fprintf(stderr, "bd-overlay: %s\n", msg);
  exit(1);
}

static void free_shapes(void) {
  Shape *s = shapes;
  while (s) {
    Shape *n = s->next;
    free(s);
    s = n;
  }
  shapes = NULL;
}

static void add_shape(Shape *s) {
  s->next = shapes;
  shapes = s;
  dirty_flag = 1;
}

static int parse_color(const char *s) {
  if (!s) return 0;
  if (strcmp(s, "red") == 0) return 1;
  if (strcmp(s, "green") == 0) return 2;
  if (strcmp(s, "amber") == 0 || strcmp(s, "yellow") == 0 || strcmp(s, "orange") == 0) return 3;
  if (strcmp(s, "white") == 0) return 4;
  if (strcmp(s, "black") == 0) return 5;
  return 0;
}

static void color_rgb(int color, double *r, double *g, double *b) {
  switch (color) {
    case 1: *r = 1.0; *g = 0.23; *b = 0.19; break;      /* red */
    case 2: *r = 0.20; *g = 0.78; *b = 0.35; break;      /* green */
    case 3: *r = 1.0; *g = 0.62; *b = 0.04; break;       /* amber */
    case 4: *r = 1.0; *g = 1.0; *b = 1.0; break;         /* white */
    case 5: *r = 0.0; *g = 0.0; *b = 0.0; break;         /* black */
    default: *r = 0.18; *g = 0.48; *b = 1.0; break;      /* blue */
  }
}

/* Command parsing -------------------------------------------------------- */

static char *next_tok(char **p) {
  char *s = *p;
  while (*s == ' ' || *s == '\t') s++;
  if (!*s) {
    *p = s;
    return NULL;
  }
  char *start = s;
  while (*s && *s != ' ' && *s != '\t' && *s != '\r' && *s != '\n') s++;
  if (*s) *s++ = '\0';
  *p = s;
  return start;
}

static char *rest_text(char **p) {
  char *s = *p;
  while (*s == ' ' || *s == '\t') s++;
  size_t len = strlen(s);
  while (len > 0 && (s[len - 1] == '\n' || s[len - 1] == '\r')) s[--len] = '\0';
  *p = s + len;
  return s;
}

static int maybe_take_ttl(char **p, long long *out) {
  char *s = *p;
  while (*s == ' ' || *s == '\t') s++;
  if (strncmp(s, "ttl=", 4) != 0) return 0;
  char *q = s + 4;
  if (*q < '0' || *q > '9') return 0;
  while (*q >= '0' && *q <= '9') q++;
  if (*q && *q != ' ' && *q != '\t' && *q != '\r' && *q != '\n') return 0;
  long long v = strtoll(s + 4, NULL, 10);
  if (v < 0) v = 0;
  *out = v;
  *p = q;
  return 1;
}

static void decode_escapes(const char *src, char *dst, size_t cap) {
  size_t j = 0;
  for (const char *p = src; *p && j + 1 < cap; p++) {
    if (*p == '\\' && p[1]) {
      char c = p[1];
      if (c == 'n') { dst[j++] = '\n'; p++; }
      else if (c == 't') { dst[j++] = '\t'; p++; }
      else if (c == 'r') { dst[j++] = '\r'; p++; }
      else if (c == '\\') { dst[j++] = '\\'; p++; }
      else { dst[j++] = *p; }
    } else {
      dst[j++] = *p;
    }
  }
  dst[j] = '\0';
}

static long long shape_expiry(long long inline_ttl, int has_inline, long long stream_ttl) {
  long long ttl = has_inline ? inline_ttl : stream_ttl;
  if (ttl > 0) return now_ms() + ttl;
  return 0;
}

static void parse_command(char *line, long long *stream_ttl) {
  if (!line) return;
  char *p = line;
  char *tok = next_tok(&p);
  if (!tok) return;
  if (strcmp(tok, "clear") == 0) {
    free_shapes();
    dirty_flag = 1;
    return;
  }
  if (strcmp(tok, "ttl") == 0) {
    char *v = next_tok(&p);
    if (v) {
      long long ms = strtoll(v, NULL, 10);
      if (ms < 0) ms = 0;
      *stream_ttl = ms;
    }
    return;
  }
  if (strcmp(tok, "quit") == 0 || strcmp(tok, "shutdown") == 0) {
    quit_flag = 1;
    return;
  }
  if (strcmp(tok, "ping") == 0 || strcmp(tok, "status") == 0) return;

  Shape *s = calloc(1, sizeof(Shape));
  if (!s) return;
  int known = 1;
  if (strcmp(tok, "mark") == 0) {
    s->type = SHAPE_MARK;
    char *xs = next_tok(&p), *ys = next_tok(&p);
    if (!xs || !ys) { free(s); return; }
    s->x = atof(xs);
    s->y = atof(ys);
    char *cs = next_tok(&p);
    s->color = parse_color(cs);
    long long ttl = 0;
    int has_ttl = maybe_take_ttl(&p, &ttl);
    char *rest = rest_text(&p);
    decode_escapes(rest ? rest : "", s->label, sizeof(s->label));
    s->expires_ms = shape_expiry(ttl, has_ttl, *stream_ttl);
  } else if (strcmp(tok, "arrow") == 0) {
    s->type = SHAPE_ARROW;
    char *xs = next_tok(&p), *ys = next_tok(&p), *x2 = next_tok(&p), *y2 = next_tok(&p);
    if (!xs || !ys || !x2 || !y2) { free(s); return; }
    s->x = atof(xs);
    s->y = atof(ys);
    s->x2 = atof(x2);
    s->y2 = atof(y2);
    s->color = 0;
    char *save = p;
    while (*save == ' ' || *save == '\t') save++;
    if (strncmp(save, "ttl=", 4) != 0) {
      char *cs = next_tok(&p);
      if (cs) s->color = parse_color(cs);
    }
    long long ttl = 0;
    int has_ttl = maybe_take_ttl(&p, &ttl);
    s->expires_ms = shape_expiry(ttl, has_ttl, *stream_ttl);
  } else if (strcmp(tok, "draw") == 0) {
    s->type = SHAPE_DRAW;
    char *cs = next_tok(&p);
    long long ttl = 0;
    int has_ttl = maybe_take_ttl(&p, &ttl);
    if (cs && strncmp(cs, "ttl=", 4) == 0) {
      s->color = 0;
      char *end = cs + 4;
      if (*end >= '0' && *end <= '9') {
        ttl = strtoll(end, NULL, 10);
        if (ttl < 0) ttl = 0;
        has_ttl = 1;
      }
    } else {
      s->color = parse_color(cs);
    }
    char *xs, *ys;
    while ((xs = next_tok(&p)) && (ys = next_tok(&p))) {
      if (s->npts < 128) {
        s->pts[s->npts][0] = atof(xs);
        s->pts[s->npts][1] = atof(ys);
        s->npts++;
      }
    }
    if (s->npts < 2) { free(s); return; }
    s->expires_ms = shape_expiry(ttl, has_ttl, *stream_ttl);
  } else if (strcmp(tok, "text") == 0) {
    s->type = SHAPE_TEXT;
    char *xs = next_tok(&p), *ys = next_tok(&p);
    if (!xs || !ys) { free(s); return; }
    s->x = atof(xs);
    s->y = atof(ys);
    s->color = 0;
    char *save = p;
    while (*save == ' ' || *save == '\t') save++;
    if (strncmp(save, "ttl=", 4) != 0) {
      char *cs = next_tok(&p);
      if (cs) s->color = parse_color(cs);
    }
    long long ttl = 0;
    int has_ttl = maybe_take_ttl(&p, &ttl);
    char *body = rest_text(&p);
    decode_escapes(body ? body : "", s->label, sizeof(s->label));
    if (!s->label[0]) { free(s); return; }
    s->expires_ms = shape_expiry(ttl, has_ttl, *stream_ttl);
  } else {
    known = 0;
  }
  if (!known) { free(s); return; }
  add_shape(s);
}

static void parse_file(const char *path) {
  FILE *f = fopen(path, "r");
  if (!f) return;
  char buf[4096];
  long long ttl = default_ttl_ms;
  while (fgets(buf, sizeof(buf), f)) parse_command(buf, &ttl);
  fclose(f);
}

static int prune_expired(long long now) {
  int removed = 0;
  Shape **pp = &shapes;
  while (*pp) {
    Shape *s = *pp;
    if (s->expires_ms > 0 && s->expires_ms <= now) {
      *pp = s->next;
      free(s);
      removed = 1;
    } else {
      pp = &s->next;
    }
  }
  if (removed) dirty_flag = 1;
  return removed;
}

static long long next_expiry_ms(void) {
  long long best = 0;
  for (Shape *s = shapes; s; s = s->next) {
    if (s->expires_ms > 0 && (best == 0 || s->expires_ms < best)) best = s->expires_ms;
  }
  return best;
}

/* Wayland layer-shell outputs ------------------------------------------- */

struct Output {
  struct wl_output *wl_output;
  struct wl_surface *surface;
  struct zwlr_layer_surface_v1 *layer_surface;
  struct wl_buffer *buffer;
  void *shm_data;
  size_t shm_size;
  int width, height;
  int configured;
  struct Output *next;
};

static struct wl_display *display = NULL;
static struct wl_compositor *compositor = NULL;
static struct wl_shm *shm = NULL;
static struct zwlr_layer_shell_v1 *layer_shell = NULL;
static struct Output *outputs = NULL;
static int registry_ready = 0;
static int any_closed = 0;

static void layer_configure(void *data, struct zwlr_layer_surface_v1 *ls, uint32_t serial, uint32_t w, uint32_t h) {
  struct Output *o = (struct Output *)data;
  zwlr_layer_surface_v1_ack_configure(ls, serial);
  if (w > 0 && h > 0) {
    o->width = (int)w;
    o->height = (int)h;
  }
  o->configured = 1;
  dirty_flag = 1;
}

static void layer_closed(void *data, struct zwlr_layer_surface_v1 *ls) {
  (void)data;
  (void)ls;
  any_closed = 1;
}

static const struct zwlr_layer_surface_v1_listener layer_listener = { layer_configure, layer_closed };

static void buffer_release(void *data, struct wl_buffer *b) {
  (void)data;
  (void)b;
}

static const struct wl_buffer_listener buffer_listener = { buffer_release };

static struct Output *output_new(struct wl_output *wl_output) {
  struct Output *o = calloc(1, sizeof(struct Output));
  if (!o) return NULL;
  o->wl_output = wl_output;
  o->next = outputs;
  outputs = o;
  return o;
}

static void output_destroy(struct Output *o) {
  if (!o) return;
  if (o->buffer) wl_buffer_destroy(o->buffer);
  if (o->shm_data && o->shm_size > 0) munmap(o->shm_data, o->shm_size);
  if (o->layer_surface) zwlr_layer_surface_v1_destroy(o->layer_surface);
  if (o->surface) wl_surface_destroy(o->surface);
  if (o->wl_output) wl_output_destroy(o->wl_output);
  free(o);
}

static void create_output_surface(struct Output *o) {
  if (!o || !compositor || !layer_shell) return;
  o->surface = wl_compositor_create_surface(compositor);
  if (!o->surface) return;
  o->layer_surface = zwlr_layer_shell_v1_get_layer_surface(
      layer_shell, o->surface, o->wl_output, ZWLR_LAYER_SHELL_V1_LAYER_OVERLAY, "blood-drive-overlay");
  zwlr_layer_surface_v1_add_listener(o->layer_surface, &layer_listener, o);
  zwlr_layer_surface_v1_set_anchor(o->layer_surface,
                                   ZWLR_LAYER_SURFACE_V1_ANCHOR_TOP | ZWLR_LAYER_SURFACE_V1_ANCHOR_BOTTOM |
                                   ZWLR_LAYER_SURFACE_V1_ANCHOR_LEFT | ZWLR_LAYER_SURFACE_V1_ANCHOR_RIGHT);
  zwlr_layer_surface_v1_set_exclusive_zone(o->layer_surface, -1);
  zwlr_layer_surface_v1_set_keyboard_interactivity(o->layer_surface, 0);
  struct wl_region *empty = wl_compositor_create_region(compositor);
  if (empty) {
    wl_surface_set_input_region(o->surface, empty);
    wl_region_destroy(empty);
  }
  wl_surface_commit(o->surface);
}

static int ensure_output_buffer(struct Output *o) {
  if (!shm || o->width <= 0 || o->height <= 0) return -1;
  size_t stride = (size_t)o->width * 4u;
  size_t size = stride * (size_t)o->height;
  if (o->buffer && o->shm_data && o->shm_size == size) return 0;
  if (o->buffer) {
    wl_buffer_destroy(o->buffer);
    o->buffer = NULL;
  }
  if (o->shm_data && o->shm_size > 0) {
    munmap(o->shm_data, o->shm_size);
    o->shm_data = NULL;
  }
  int fd = memfd_create("blood-drive-overlay", MFD_CLOEXEC);
  if (fd < 0) return -1;
  if (ftruncate(fd, (off_t)size) < 0) {
    close(fd);
    return -1;
  }
  void *data = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
  if (data == MAP_FAILED) {
    close(fd);
    return -1;
  }
  struct wl_shm_pool *pool = wl_shm_create_pool(shm, fd, (int)size);
  o->buffer = wl_shm_pool_create_buffer(pool, 0, o->width, o->height, (int)stride, WL_SHM_FORMAT_ARGB8888);
  wl_shm_pool_destroy(pool);
  close(fd);
  if (!o->buffer) {
    munmap(data, size);
    return -1;
  }
  wl_buffer_add_listener(o->buffer, &buffer_listener, NULL);
  o->shm_data = data;
  o->shm_size = size;
  return 0;
}

static double sx(double norm, int width) {
  return norm / 1000.0 * (double)(width > 1 ? width - 1 : 1);
}

static double sy(double norm, int height) {
  return norm / 1000.0 * (double)(height > 1 ? height - 1 : 1);
}

static void draw_text_shape(cairo_t *cr, const Shape *s, int width, int height) {
  double r, g, b;
  color_rgb(s->color, &r, &g, &b);
  double px = sx(s->x, width);
  double py = sy(s->y, height);
  char *copy = strdup(s->label);
  if (!copy) return;
  char *lines[32];
  int nlines = 0;
  char *p = copy;
  while (p && nlines < 32) {
    lines[nlines++] = p;
    char *nl = strchr(p, '\n');
    if (nl) {
      *nl = '\0';
      p = nl + 1;
    } else {
      p = NULL;
    }
  }
  cairo_select_font_face(cr, "Sans", CAIRO_FONT_SLANT_NORMAL, CAIRO_FONT_WEIGHT_BOLD);
  cairo_set_font_size(cr, 20.0);
  double maxw = 0.0;
  for (int i = 0; i < nlines; i++) {
    cairo_text_extents_t te;
    cairo_text_extents(cr, lines[i], &te);
    if (te.x_advance > maxw) maxw = te.x_advance;
  }
  double lineh = 24.0;
  double pad = 10.0;
  double boxw = maxw + pad * 2.0;
  double boxh = (double)nlines * lineh + pad * 2.0 - 4.0;
  double bx = px;
  double by = py;
  if (bx + boxw > (double)width - 4.0) bx = (double)width - boxw - 4.0;
  if (bx < 4.0) bx = 4.0;
  if (by + boxh > (double)height - 4.0) by = (double)height - boxh - 4.0;
  if (by < 4.0) by = 4.0;
  cairo_set_source_rgba(cr, 0.05, 0.07, 0.10, 0.86);
  cairo_rectangle(cr, bx, by, boxw, boxh);
  cairo_fill(cr);
  cairo_set_source_rgba(cr, r, g, b, 0.95);
  cairo_set_line_width(cr, 2.0);
  cairo_rectangle(cr, bx + 1.0, by + 1.0, boxw - 2.0, boxh - 2.0);
  cairo_stroke(cr);
  cairo_set_source_rgba(cr, r, g, b, 1.0);
  for (int i = 0; i < nlines; i++) {
    cairo_move_to(cr, bx + pad, by + pad + 18.0 + (double)i * lineh);
    cairo_show_text(cr, lines[i]);
  }
  free(copy);
}

static void render_output(struct Output *o) {
  if (!o || !o->configured || o->width <= 0 || o->height <= 0) return;
  if (ensure_output_buffer(o) != 0 || !o->shm_data) return;
  cairo_surface_t *cs = cairo_image_surface_create_for_data(
      (unsigned char *)o->shm_data, CAIRO_FORMAT_ARGB32, o->width, o->height, o->width * 4);
  cairo_t *cr = cairo_create(cs);
  cairo_set_operator(cr, CAIRO_OPERATOR_SOURCE);
  cairo_set_source_rgba(cr, 0, 0, 0, 0);
  cairo_paint(cr);
  cairo_set_operator(cr, CAIRO_OPERATOR_OVER);
  for (Shape *s = shapes; s; s = s->next) {
    if (s->type == SHAPE_TEXT) {
      draw_text_shape(cr, s, o->width, o->height);
      continue;
    }
    double r, g, b;
    color_rgb(s->color, &r, &g, &b);
    cairo_set_source_rgba(cr, r, g, b, 0.95);
    cairo_set_line_width(cr, 5.0);
    if (s->type == SHAPE_MARK) {
      double px = sx(s->x, o->width), py = sy(s->y, o->height);
      double radius = 28.0;
      if (s->label[0]) radius = fmax(28.0, (double)strlen(s->label) * 7.0 + 18.0);
      if (s->label[0] && strstr(s->label, "box")) {
        cairo_rectangle(cr, px - radius, py - radius * 0.6, radius * 2.0, radius * 1.2);
        cairo_stroke(cr);
      } else {
        cairo_arc(cr, px, py, radius, 0, 2.0 * M_PI);
        cairo_stroke(cr);
      }
      if (s->label[0]) {
        cairo_select_font_face(cr, "Sans", CAIRO_FONT_SLANT_NORMAL, CAIRO_FONT_WEIGHT_BOLD);
        cairo_set_font_size(cr, 18.0);
        cairo_text_extents_t te;
        cairo_text_extents(cr, s->label, &te);
        double tx = px + radius + 10.0;
        if (tx + te.width + 12.0 > (double)o->width) tx = px - radius - te.width - 22.0;
        if (tx < 4.0) tx = 4.0;
        double ty = py - 8.0;
        cairo_set_source_rgba(cr, 0.05, 0.07, 0.10, 0.82);
        cairo_rectangle(cr, tx - 6.0, ty - te.height - 4.0, te.width + 12.0, te.height + 12.0);
        cairo_fill(cr);
        cairo_set_source_rgba(cr, 1, 1, 1, 1);
        cairo_move_to(cr, tx, ty);
        cairo_show_text(cr, s->label);
      }
    } else if (s->type == SHAPE_ARROW) {
      double x1 = sx(s->x, o->width), y1 = sy(s->y, o->height);
      double x2 = sx(s->x2, o->width), y2 = sy(s->y2, o->height);
      cairo_move_to(cr, x1, y1);
      cairo_line_to(cr, x2, y2);
      cairo_stroke(cr);
      double ang = atan2(y2 - y1, x2 - x1);
      double hl = 18.0;
      cairo_move_to(cr, x2, y2);
      cairo_line_to(cr, x2 - hl * cos(ang - 0.45), y2 - hl * sin(ang - 0.45));
      cairo_move_to(cr, x2, y2);
      cairo_line_to(cr, x2 - hl * cos(ang + 0.45), y2 - hl * sin(ang + 0.45));
      cairo_stroke(cr);
    } else if (s->type == SHAPE_DRAW) {
      for (int i = 0; i < s->npts; i++) {
        double px = sx(s->pts[i][0], o->width), py = sy(s->pts[i][1], o->height);
        if (i == 0) cairo_move_to(cr, px, py);
        else cairo_line_to(cr, px, py);
      }
      cairo_stroke(cr);
    }
  }
  cairo_destroy(cr);
  cairo_surface_flush(cs);
  cairo_surface_destroy(cs);
  wl_surface_attach(o->surface, o->buffer, 0, 0);
  wl_surface_damage_buffer(o->surface, 0, 0, o->width, o->height);
  wl_surface_commit(o->surface);
}

static void render_all(void) {
  for (struct Output *o = outputs; o; o = o->next) render_output(o);
}

static void registry_global(void *data, struct wl_registry *reg, uint32_t name, const char *iface, uint32_t ver) {
  (void)data;
  if (strcmp(iface, wl_compositor_interface.name) == 0) {
    compositor = wl_registry_bind(reg, name, &wl_compositor_interface, ver < 4 ? ver : 4);
  } else if (strcmp(iface, wl_shm_interface.name) == 0) {
    shm = wl_registry_bind(reg, name, &wl_shm_interface, 1);
  } else if (strcmp(iface, zwlr_layer_shell_v1_interface.name) == 0) {
    layer_shell = wl_registry_bind(reg, name, &zwlr_layer_shell_v1_interface, 1);
  } else if (strcmp(iface, wl_output_interface.name) == 0) {
    struct wl_output *wo = wl_registry_bind(reg, name, &wl_output_interface, 1);
    struct Output *o = output_new(wo);
    if (o && registry_ready) create_output_surface(o);
  }
}

static void registry_remove(void *data, struct wl_registry *reg, uint32_t name) {
  (void)data;
  (void)reg;
  (void)name;
}

static const struct wl_registry_listener registry_listener = { registry_global, registry_remove };

static void wayland_connect(void) {
  display = wl_display_connect(NULL);
  if (!display) die("cannot connect to Wayland display");
  struct wl_registry *reg = wl_display_get_registry(display);
  wl_registry_add_listener(reg, &registry_listener, NULL);
  wl_display_roundtrip(display);
  if (!compositor || !shm || !layer_shell) die("compositor lacks wl_compositor/wl_shm/zwlr_layer_shell_v1");
  if (!outputs) output_new(NULL);
  registry_ready = 1;
  for (struct Output *o = outputs; o; o = o->next) create_output_surface(o);
  wl_display_roundtrip(display);
  for (int i = 0; i < 200; i++) {
    int pending = 0;
    for (struct Output *o = outputs; o; o = o->next) {
      if (!o->configured) pending = 1;
    }
    if (!pending || any_closed || g_stop) break;
    if (wl_display_dispatch(display) < 0) break;
  }
  int ready = 0;
  for (struct Output *o = outputs; o; o = o->next) {
    if (o->configured && o->width > 0 && o->height > 0) ready = 1;
  }
  if (!ready) die("layer surface was not configured");
}

static void wayland_cleanup(void) {
  struct Output *o = outputs;
  while (o) {
    struct Output *n = o->next;
    output_destroy(o);
    o = n;
  }
  outputs = NULL;
  if (layer_shell) zwlr_layer_shell_v1_destroy(layer_shell);
  if (compositor) wl_compositor_destroy(compositor);
  if (shm) wl_shm_destroy(shm);
  if (display) wl_display_disconnect(display);
  layer_shell = NULL;
  compositor = NULL;
  shm = NULL;
  display = NULL;
}

/* Control socket --------------------------------------------------------- */

typedef struct Client {
  int fd;
  char buf[CLIENT_BUF];
  size_t len;
  long long ttl_ms;
} Client;

static int client_count = 0;

static int ensure_parent_dir(const char *path) {
  char dir[512];
  snprintf(dir, sizeof(dir), "%s", path);
  char *slash = strrchr(dir, '/');
  if (!slash || slash == dir) return 0;
  *slash = '\0';
  struct stat st;
  if (stat(dir, &st) == 0) {
    if (!S_ISDIR(st.st_mode)) return -1;
    const char *base = strrchr(dir, '/');
    base = base ? base + 1 : dir;
    if (strncmp(base, "blood-drive-", 12) == 0 && st.st_uid == geteuid()) chmod(dir, 0700);
    return 0;
  }
  if (mkdir(dir, 0700) != 0 && errno != EEXIST) return -1;
  chmod(dir, 0700);
  return 0;
}

static int setup_socket(const char *path) {
  if (!path || !*path) return -1;
  if (strlen(path) >= sizeof(((struct sockaddr_un *)0)->sun_path)) {
    fprintf(stderr, "bd-overlay: socket path is too long\n");
    return -1;
  }
  if (ensure_parent_dir(path) != 0) {
    fprintf(stderr, "bd-overlay: cannot create socket directory\n");
    return -1;
  }
  struct stat st;
  if (lstat(path, &st) == 0) {
    int probe = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (probe >= 0) {
      struct sockaddr_un addr;
      memset(&addr, 0, sizeof(addr));
      addr.sun_family = AF_UNIX;
      snprintf(addr.sun_path, sizeof(addr.sun_path), "%s", path);
      int rc = connect(probe, (struct sockaddr *)&addr, sizeof(addr));
      close(probe);
      if (rc == 0) {
        /* Another daemon already owns this socket. */
        return 1;
      }
    }
    unlink(path);
  }
  umask(0077);
  int fd = socket(AF_UNIX, SOCK_STREAM | SOCK_CLOEXEC, 0);
  if (fd < 0) return -1;
  struct sockaddr_un addr;
  memset(&addr, 0, sizeof(addr));
  addr.sun_family = AF_UNIX;
  snprintf(addr.sun_path, sizeof(addr.sun_path), "%s", path);
  if (bind(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
    fprintf(stderr, "bd-overlay: bind %s failed: %s\n", path, strerror(errno));
    close(fd);
    return -1;
  }
  chmod(path, 0600);
  if (listen(fd, 16) != 0) {
    close(fd);
    unlink(path);
    return -1;
  }
  int flags = fcntl(fd, F_GETFL, 0);
  if (flags >= 0) fcntl(fd, F_SETFL, flags | O_NONBLOCK);
  return fd;
}

static void close_client(Client *clients, int idx) {
  if (idx < 0 || idx >= client_count) return;
  close(clients[idx].fd);
  if (idx != client_count - 1) clients[idx] = clients[client_count - 1];
  client_count--;
}

static void process_client_data(Client *c, int *dirty) {
  while (c->len > 0) {
    char *nl = memchr(c->buf, '\n', c->len);
    if (!nl) break;
    size_t offset = (size_t)(nl - c->buf);
    *nl = '\0';
    long long ttl = c->ttl_ms;
    parse_command(c->buf, &ttl);
    c->ttl_ms = ttl;
    size_t consumed = offset + 1;
    memmove(c->buf, c->buf + consumed, c->len - consumed);
    c->len -= consumed;
    *dirty = 1;
    last_activity_ms = now_ms();
    if (quit_flag) break;
  }
}

static int daemon_loop(const char *socket_path) {
  wayland_connect();
  int lfd = setup_socket(socket_path);
  if (lfd == 1) {
    wayland_cleanup();
    return 0;
  }
  if (lfd < 0) {
    wayland_cleanup();
    return 1;
  }
  Client clients[MAX_CLIENTS];
  memset(clients, 0, sizeof(clients));
  last_activity_ms = now_ms();
  dirty_flag = 1;
  while (!g_stop && !quit_flag && !any_closed) {
    long long now = now_ms();
    prune_expired(now);
    if (dirty_flag) {
      render_all();
      dirty_flag = 0;
      if (display) wl_display_flush(display);
    }
    long long timeout = 200;
    long long exp = next_expiry_ms();
    if (exp > 0) {
      long long d = exp - now;
      if (d < 0) d = 0;
      if (d < timeout) timeout = d;
    }
    if (idle_seconds > 0) {
      long long remain = last_activity_ms + idle_seconds * 1000LL - now;
      if (remain < 0) remain = 0;
      if (remain < timeout) timeout = remain;
    }
    struct pollfd pfds[2 + MAX_CLIENTS];
    int nfds = 0;
    int wl_idx = nfds;
    pfds[nfds].fd = wl_display_get_fd(display);
    pfds[nfds].events = POLLIN;
    pfds[nfds].revents = 0;
    nfds++;
    int listen_idx = nfds;
    pfds[nfds].fd = lfd;
    pfds[nfds].events = POLLIN;
    pfds[nfds].revents = 0;
    nfds++;
    for (int i = 0; i < client_count; i++) {
      pfds[nfds].fd = clients[i].fd;
      pfds[nfds].events = POLLIN;
      pfds[nfds].revents = 0;
      nfds++;
    }
    int pr = poll(pfds, (nfds_t)nfds, (int)timeout);
    if (pr < 0) {
      if (errno == EINTR) continue;
      break;
    }
    if (pfds[wl_idx].revents & (POLLIN | POLLERR | POLLHUP)) {
      if (wl_display_dispatch(display) < 0) break;
    }
    wl_display_flush(display);
    if (pfds[listen_idx].revents & POLLIN) {
      for (;;) {
        int cfd = accept4(lfd, NULL, NULL, SOCK_NONBLOCK | SOCK_CLOEXEC);
        if (cfd < 0) break;
        if (client_count >= MAX_CLIENTS) {
          close(cfd);
          continue;
        }
        memset(&clients[client_count], 0, sizeof(Client));
        clients[client_count].fd = cfd;
        clients[client_count].ttl_ms = default_ttl_ms;
        client_count++;
      }
    }
    /* Nonblocking read pass over every open client (including newly
       accepted ones). */
    int extra_dirty = 0;
    for (int i = client_count - 1; i >= 0; i--) {
      if (i >= client_count) continue;
      int fd = clients[i].fd;
      int drop = 0;
      for (;;) {
        if (clients[i].len >= sizeof(clients[i].buf)) {
          drop = 1;
          break;
        }
        ssize_t n = read(fd, clients[i].buf + clients[i].len, sizeof(clients[i].buf) - clients[i].len);
        if (n > 0) {
          clients[i].len += (size_t)n;
          process_client_data(&clients[i], &extra_dirty);
          if (quit_flag) break;
        } else if (n == 0) {
          if (clients[i].len > 0) {
            clients[i].buf[clients[i].len] = '\0';
            long long ttl = clients[i].ttl_ms;
            parse_command(clients[i].buf, &ttl);
            clients[i].len = 0;
            extra_dirty = 1;
          }
          drop = 1;
          break;
        } else {
          if (errno == EAGAIN || errno == EWOULDBLOCK) break;
          drop = 1;
          break;
        }
      }
      if (drop) close_client(clients, i);
    }
    if (extra_dirty) dirty_flag = 1;
    if (quit_flag) break;
    if (idle_seconds > 0 && now_ms() - last_activity_ms >= idle_seconds * 1000LL) break;
  }
  for (int i = client_count - 1; i >= 0; i--) close_client(clients, i);
  close(lfd);
  unlink(socket_path);
  return 0;
}

/* Program entry ---------------------------------------------------------- */

int main(int argc, char **argv) {
  long long linger_ms = 4000;
  const char *file = NULL;
  const char *socket_path = NULL;
  char *cmds[64];
  int ncmds = 0;
  int daemon_mode = 0;
  int i;
  for (i = 1; i < argc; i++) {
    if (strcmp(argv[i], "--linger-ms") == 0 && i + 1 < argc) {
      linger_ms = atol(argv[++i]);
    } else if (strcmp(argv[i], "--ttl-ms") == 0 && i + 1 < argc) {
      default_ttl_ms = atoll(argv[++i]);
      if (default_ttl_ms < 0) default_ttl_ms = 0;
    } else if (strcmp(argv[i], "--idle-seconds") == 0 && i + 1 < argc) {
      idle_seconds = atoll(argv[++i]);
      if (idle_seconds < 0) idle_seconds = 0;
    } else if (strcmp(argv[i], "--socket") == 0 && i + 1 < argc) {
      socket_path = argv[++i];
      daemon_mode = 1;
    } else if (strcmp(argv[i], "--daemon") == 0) {
      daemon_mode = 1;
    } else if (strcmp(argv[i], "--file") == 0 && i + 1 < argc) {
      file = argv[++i];
    } else if (strcmp(argv[i], "--cmd") == 0 && i + 1 < argc) {
      if (ncmds < 64) cmds[ncmds++] = argv[++i];
    }
  }
  signal(SIGPIPE, SIG_IGN);
  signal(SIGTERM, on_signal);
  signal(SIGINT, on_signal);

  if (daemon_mode) {
    if (!socket_path || !*socket_path) {
      const char *runtime = getenv("XDG_RUNTIME_DIR");
      static char fallback[512];
      if (runtime && *runtime) {
        snprintf(fallback, sizeof(fallback), "%s/blood-drive-overlay.sock", runtime);
      } else {
        const char *tmp = getenv("TMPDIR");
        if (!tmp || !*tmp) tmp = "/tmp";
        const char *user = getenv("USER");
        if (!user || !*user) user = "user";
        snprintf(fallback, sizeof(fallback), "%s/blood-drive-%s/overlay.sock", tmp, user);
      }
      socket_path = fallback;
    }
    int rc = daemon_loop(socket_path);
    free_shapes();
    wayland_cleanup();
    return rc;
  }

  /* One-shot compatibility mode: load commands, show one window, linger. */
  for (int ci = 0; ci < ncmds; ci++) {
    char *copy = strdup(cmds[ci]);
    if (copy) {
      long long ttl = default_ttl_ms;
      parse_command(copy, &ttl);
      free(copy);
    }
  }
  if (file) parse_file(file);
  wayland_connect();
  dirty_flag = 1;
  long long start = now_ms();
  while (!any_closed && !g_stop && !quit_flag) {
    long long now = now_ms();
    prune_expired(now);
    if (dirty_flag) {
      render_all();
      dirty_flag = 0;
      if (display) wl_display_flush(display);
    }
    if (linger_ms >= 0 && now - start >= linger_ms) break;
    int timeout = 200;
    long long exp = next_expiry_ms();
    if (exp > 0) {
      long long d = exp - now;
      if (d < 0) d = 0;
      if (d < timeout) timeout = d;
    }
    struct pollfd pfd;
    pfd.fd = wl_display_get_fd(display);
    pfd.events = POLLIN;
    pfd.revents = 0;
    int pr = poll(&pfd, 1, timeout);
    if (pr > 0 && (pfd.revents & (POLLIN | POLLERR | POLLHUP))) {
      if (wl_display_dispatch(display) < 0) break;
    }
    wl_display_flush(display);
  }
  free_shapes();
  wayland_cleanup();
  return 0;
}
