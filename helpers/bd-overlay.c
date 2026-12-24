#define _GNU_SOURCE
#include <cairo/cairo.h>
#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <poll.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
#include <wayland-client.h>
#include "wlr-layer-shell-unstable-v1-client-protocol.h"

struct wl_compositor *compositor;
struct wl_shm *shm;
struct zwlr_layer_shell_v1 *layer_shell;
struct wl_surface *surface;
struct zwlr_layer_surface_v1 *layer_surface;
struct wl_buffer *buffer;
void *shm_data = NULL;
int width = 0, height = 0;
int configured = 0, closed_flag = 0;

enum { SHAPE_MARK, SHAPE_ARROW, SHAPE_DRAW };
typedef struct Shape {
  int type;
  int color;
  double x, y, x2, y2;
  double pts[128][2];
  int npts;
  char label[160];
  struct Shape *next;
} Shape;
Shape *shapes = NULL;

static void die(const char *msg) { fprintf(stderr, "bd-overlay: %s\n", msg); exit(1); }

static void registry_global(void *data, struct wl_registry *reg, uint32_t name, const char *iface, uint32_t ver) {
  if (strcmp(iface, wl_compositor_interface.name) == 0) compositor = wl_registry_bind(reg, name, &wl_compositor_interface, 4);
  else if (strcmp(iface, wl_shm_interface.name) == 0) shm = wl_registry_bind(reg, name, &wl_shm_interface, 1);
  else if (strcmp(iface, zwlr_layer_shell_v1_interface.name) == 0) layer_shell = wl_registry_bind(reg, name, &zwlr_layer_shell_v1_interface, 1);
}
static void registry_remove(void *data, struct wl_registry *reg, uint32_t name) {}
static const struct wl_registry_listener registry_listener = { registry_global, registry_remove };

static void layer_configure(void *data, struct zwlr_layer_surface_v1 *ls, uint32_t serial, uint32_t w, uint32_t h) {
  zwlr_layer_surface_v1_ack_configure(ls, serial);
  if (w > 0 && h > 0) { width = (int)w; height = (int)h; }
  configured = 1;
}
static void layer_closed(void *data, struct zwlr_layer_surface_v1 *ls) { closed_flag = 1; }
static const struct zwlr_layer_surface_v1_listener layer_listener = { layer_configure, layer_closed };

static void buffer_release(void *data, struct wl_buffer *b) {}
static const struct wl_buffer_listener buffer_listener = { buffer_release };

static void color_rgb(int color, double *r, double *g, double *b) {
  switch (color) {
    case 0: *r = 0.18; *g = 0.48; *b = 1.0; break;      /* blue */
    case 1: *r = 1.0; *g = 0.23; *b = 0.19; break;       /* red */
    case 2: *r = 0.20; *g = 0.78; *b = 0.35; break;      /* green */
    case 3: *r = 1.0; *g = 0.62; *b = 0.04; break;       /* amber */
    case 4: *r = 1.0; *g = 1.0; *b = 1.0; break;         /* white */
    case 5: *r = 0.0; *g = 0.0; *b = 0.0; break;         /* black */
    default: *r = 0.18; *g = 0.48; *b = 1.0; break;
  }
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

static void add_shape(Shape *s) {
  s->next = shapes;
  shapes = s;
}

static void parse_command(char *line) {
  char *nl = strchr(line, '\n');
  if (nl) *nl = '\0';
  char *save = NULL;
  char *tok = strtok_r(line, " ", &save);
  if (!tok) return;
  if (strcmp(tok, "clear") == 0) {
    Shape *s = shapes;
    while (s) { Shape *n = s->next; free(s); s = n; }
    shapes = NULL;
    return;
  }
  Shape *s = calloc(1, sizeof(Shape));
  if (!s) return;
  if (strcmp(tok, "mark") == 0) {
    s->type = SHAPE_MARK;
    char *xs = strtok_r(NULL, " ", &save), *ys = strtok_r(NULL, " ", &save), *cs = strtok_r(NULL, " ", &save);
    if (!xs || !ys) { free(s); return; }
    s->x = atof(xs); s->y = atof(ys); s->color = parse_color(cs);
    char *rest = strtok_r(NULL, "", &save);
    if (rest) {
      while (*rest == ' ') rest++;
      snprintf(s->label, sizeof(s->label), "%s", rest);
    }
  } else if (strcmp(tok, "arrow") == 0) {
    s->type = SHAPE_ARROW;
    char *xs = strtok_r(NULL, " ", &save), *ys = strtok_r(NULL, " ", &save);
    char *x2 = strtok_r(NULL, " ", &save), *y2 = strtok_r(NULL, " ", &save), *cs = strtok_r(NULL, " ", &save);
    if (!xs || !ys || !x2 || !y2) { free(s); return; }
    s->x = atof(xs); s->y = atof(ys); s->x2 = atof(x2); s->y2 = atof(y2); s->color = parse_color(cs);
  } else if (strcmp(tok, "draw") == 0) {
    s->type = SHAPE_DRAW;
    char *cs = strtok_r(NULL, " ", &save);
    s->color = parse_color(cs);
    char *xs; char *ys;
    while ((xs = strtok_r(NULL, " ", &save)) && (ys = strtok_r(NULL, " ", &save))) {
      if (s->npts < 128) {
        s->pts[s->npts][0] = atof(xs);
        s->pts[s->npts][1] = atof(ys);
        s->npts++;
      }
    }
    if (s->npts < 2) { free(s); return; }
  } else { free(s); return; }
  add_shape(s);
}

static void load_commands(const char *path, char **inline_cmds, int inline_count) {
  for (int i = 0; i < inline_count; i++) {
    char *copy = strdup(inline_cmds[i]);
    parse_command(copy);
    free(copy);
  }
  if (path) {
    FILE *f = fopen(path, "r");
    if (f) {
      char buf[4096];
      while (fgets(buf, sizeof(buf), f)) parse_command(buf);
      fclose(f);
    }
  }
}

static int create_buffer(int w, int h) {
  int stride = w * 4;
  size_t size = (size_t)stride * (size_t)h;
  int fd = memfd_create("blood-drive-overlay", 0);
  if (fd < 0) return -1;
  if (ftruncate(fd, (off_t)size) < 0) { close(fd); return -1; }
  shm_data = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
  if (shm_data == MAP_FAILED) { shm_data = NULL; close(fd); return -1; }
  struct wl_shm_pool *pool = wl_shm_create_pool(shm, fd, (int)size);
  buffer = wl_shm_pool_create_buffer(pool, 0, w, h, stride, WL_SHM_FORMAT_ARGB8888);
  wl_buffer_add_listener(buffer, &buffer_listener, NULL);
  wl_shm_pool_destroy(pool);
  close(fd);
  return 0;
}

static double sx(double norm) { return norm / 1000.0 * (double)(width > 1 ? width - 1 : 1); }
static double sy(double norm) { return norm / 1000.0 * (double)(height > 1 ? height - 1 : 1); }

static void render(void) {
  if (!configured || width <= 0 || height <= 0 || !shm_data) return;
  cairo_surface_t *cs = cairo_image_surface_create_for_data((unsigned char *)shm_data, CAIRO_FORMAT_ARGB32, width, height, width * 4);
  cairo_t *cr = cairo_create(cs);
  cairo_set_operator(cr, CAIRO_OPERATOR_SOURCE);
  cairo_set_source_rgba(cr, 0, 0, 0, 0);
  cairo_paint(cr);
  cairo_set_operator(cr, CAIRO_OPERATOR_OVER);
  for (Shape *s = shapes; s; s = s->next) {
    double r, g, b;
    color_rgb(s->color, &r, &g, &b);
    cairo_set_source_rgba(cr, r, g, b, 0.95);
    cairo_set_line_width(cr, 5.0);
    if (s->type == SHAPE_MARK) {
      double px = sx(s->x), py = sy(s->y);
      double radius = 28.0;
      if (s->label[0]) radius = fmax(28.0, (double)strlen(s->label) * 7.0 + 18.0);
      if (s->label[0] && strstr(s->label, "box")) {
        cairo_rectangle(cr, px - radius, py - radius * 0.6, radius * 2, radius * 1.2);
        cairo_stroke(cr);
      } else {
        cairo_arc(cr, px, py, radius, 0, 2 * M_PI);
        cairo_stroke(cr);
      }
      if (s->label[0]) {
        cairo_select_font_face(cr, "Sans", CAIRO_FONT_SLANT_NORMAL, CAIRO_FONT_WEIGHT_BOLD);
        cairo_set_font_size(cr, 18.0);
        cairo_text_extents_t te;
        cairo_text_extents(cr, s->label, &te);
        double tx = px + radius + 10.0;
        if (tx + te.width + 12 > width) tx = px - radius - te.width - 22.0;
        double ty = py - 8.0;
        cairo_set_source_rgba(cr, 0.05, 0.07, 0.10, 0.82);
        cairo_rectangle(cr, tx - 6, ty - te.height - 4, te.width + 12, te.height + 12);
        cairo_fill(cr);
        cairo_set_source_rgba(cr, 1, 1, 1, 1);
        cairo_move_to(cr, tx, ty);
        cairo_show_text(cr, s->label);
      }
    } else if (s->type == SHAPE_ARROW) {
      double x1 = sx(s->x), y1 = sy(s->y), x2 = sx(s->x2), y2 = sy(s->y2);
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
        double px = sx(s->pts[i][0]), py = sy(s->pts[i][1]);
        if (i == 0) cairo_move_to(cr, px, py); else cairo_line_to(cr, px, py);
      }
      cairo_stroke(cr);
    }
  }
  cairo_destroy(cr);
  cairo_surface_flush(cs);
  cairo_surface_destroy(cs);
  wl_surface_attach(surface, buffer, 0, 0);
  wl_surface_damage_buffer(surface, 0, 0, width, height);
  wl_surface_commit(surface);
}

static void flush_display(struct wl_display *dpy) { wl_display_flush(dpy); }

int main(int argc, char **argv) {
  long linger_ms = 4000;
  const char *file = NULL;
  char *cmds[64];
  int ncmds = 0;
  for (int i = 1; i < argc; i++) {
    if (strcmp(argv[i], "--linger-ms") == 0 && i + 1 < argc) { linger_ms = atol(argv[++i]); }
    else if (strcmp(argv[i], "--file") == 0 && i + 1 < argc) { file = argv[++i]; }
    else if (strcmp(argv[i], "--cmd") == 0 && i + 1 < argc) { if (ncmds < 64) cmds[ncmds++] = argv[++i]; }
  }
  load_commands(file, cmds, ncmds);

  struct wl_display *dpy = wl_display_connect(NULL);
  if (!dpy) die("cannot connect to Wayland display");
  struct wl_registry *reg = wl_display_get_registry(dpy);
  wl_registry_add_listener(reg, &registry_listener, NULL);
  wl_display_roundtrip(dpy);
  if (!compositor || !shm || !layer_shell) die("compositor lacks wl_compositor/wl_shm/zwlr_layer_shell_v1");

  surface = wl_compositor_create_surface(compositor);
  layer_surface = zwlr_layer_shell_v1_get_layer_surface(layer_shell, surface, NULL, ZWLR_LAYER_SHELL_V1_LAYER_OVERLAY, "blood-drive-overlay");
  zwlr_layer_surface_v1_add_listener(layer_surface, &layer_listener, NULL);
  zwlr_layer_surface_v1_set_anchor(layer_surface, ZWLR_LAYER_SURFACE_V1_ANCHOR_TOP | ZWLR_LAYER_SURFACE_V1_ANCHOR_BOTTOM | ZWLR_LAYER_SURFACE_V1_ANCHOR_LEFT | ZWLR_LAYER_SURFACE_V1_ANCHOR_RIGHT);
  zwlr_layer_surface_v1_set_exclusive_zone(layer_surface, -1);
  zwlr_layer_surface_v1_set_keyboard_interactivity(layer_surface, 0);
  wl_surface_commit(surface);
  while (!configured && !closed_flag) {
    if (wl_display_dispatch(dpy) < 0) break;
  }
  if (!configured || width <= 0 || height <= 0) die("layer surface was not configured");
  if (create_buffer(width, height) != 0) die("cannot allocate shm buffer");
  struct wl_region *empty = wl_compositor_create_region(compositor);
  wl_surface_set_input_region(surface, empty);
  wl_region_destroy(empty);
  render();
  flush_display(dpy);

  struct timespec start;
  clock_gettime(CLOCK_MONOTONIC, &start);
  while (!closed_flag) {
    struct pollfd fds[1];
    fds[0].fd = wl_display_get_fd(dpy);
    fds[0].events = POLLIN;
    int timeout = 200;
    if (linger_ms >= 0) {
      struct timespec now;
      clock_gettime(CLOCK_MONOTONIC, &now);
      long elapsed = (now.tv_sec - start.tv_sec) * 1000 + (now.tv_nsec - start.tv_nsec) / 1000000;
      if (elapsed >= linger_ms) break;
      long remain = linger_ms - elapsed;
      if (remain < timeout) timeout = (int)remain;
    }
    int pr = poll(fds, 1, timeout);
    if (pr > 0 && (fds[0].revents & POLLIN)) {
      wl_display_dispatch(dpy);
    }
    wl_display_flush(dpy);
  }
  if (buffer) wl_buffer_destroy(buffer);
  if (shm_data) munmap(shm_data, (size_t)width * 4 * height);
  if (layer_surface) zwlr_layer_surface_v1_destroy(layer_surface);
  if (surface) wl_surface_destroy(surface);
  if (layer_shell) zwlr_layer_shell_v1_destroy(layer_shell);
  if (compositor) wl_compositor_destroy(compositor);
  if (shm) wl_shm_destroy(shm);
  wl_display_disconnect(dpy);
  return 0;
}
