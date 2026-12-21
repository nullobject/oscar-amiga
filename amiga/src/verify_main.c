/* Headless Amiga lockstep verifier for transcoded 6809->68000 Oscar logic.
 * Reads init.bin and golden.bin into RAM, runs oscar_run_frame() for N frames,
 * checks every frame bit-for-bit against oscar_emu.py, and times oscar_run_frame(). */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

extern uint8_t oscar_ram[16384];
extern uint8_t oscar_sprbuf[2048];
extern uint8_t oscar_in0, oscar_in1, oscar_in2, oscar_vblank;
extern uint8_t oscar_dsw0, oscar_dsw1, oscar_bank;
extern uint16_t oscar_scroll_x, oscar_scroll_y;
extern int16_t oscar_idle_override;
extern int16_t oscar_idle_sub_override;
extern const uint8_t *oscar_bank_all;
extern uint8_t oscar_bank_rom[];

extern void oscar_run_frame(void);

static inline uint16_t beam_line(void) {
  volatile uint32_t *vposr = (volatile uint32_t *)0xdff004;
  return (uint16_t)((*vposr >> 8) & 0x1ff);
}

static uint16_t read_beam(void) {
  uint16_t a = beam_line();
  for (;;) {
    uint16_t b = beam_line();
    if (a == b) return a;
    a = b;
  }
}

static uint32_t djb2(const uint8_t *p, uint16_t n) {
  uint32_t h = 5381UL;
  for (uint16_t i = 0; i < n; i++) {
    h = ((h << 5) + h) ^ p[i];
  }
  return h;
}

struct GoldenFrame {
  uint8_t in0, idle_sub, idle_ee28, idle_eef7, frame_count, pad;
  uint16_t sx, sy, px, py;
  uint32_t h_player, h_shots, h_eshots, h_enem, h_spr, score;
};

int main(void) {
  FILE *fi = fopen("init.bin", "rb");
  FILE *fg = fopen("golden.bin", "rb");
  FILE *fo = fopen("verify.txt", "w");
  if (!fi || !fg || !fo) {
    if (fo) { fprintf(fo, "ERROR: missing init.bin or golden.bin\n"); fclose(fo); }
    return 1;
  }
  fread(oscar_ram, 1, 16384, fi);
  uint8_t meta[8];
  fread(meta, 1, 8, fi);
  fclose(fi);

  oscar_bank_all = oscar_bank_rom;
  oscar_bank = meta[0];
  oscar_dsw0 = meta[1];
  oscar_dsw1 = meta[2];
  oscar_in2  = meta[3];
  oscar_scroll_x = ((uint16_t)meta[4] << 8) | meta[5];
  oscar_scroll_y = ((uint16_t)meta[6] << 8) | meta[7];
  oscar_in1 = 0xFF;
  oscar_vblank = 0;

  uint16_t nframes = 0;
  fread(&nframes, 2, 1, fg);
  struct GoldenFrame *gf = malloc((size_t)nframes * sizeof(*gf));
  if (!gf) {
    fprintf(fo, "ERROR: OOM allocating golden frames\n");
    fclose(fg); fclose(fo);
    return 1;
  }
  fread(gf, sizeof(*gf), nframes, fg);
  fclose(fg);

  uint16_t matched = 0;
  uint16_t first_fail = 0xFFFF;
  uint32_t lines_sum = 0;
  uint16_t lines_max = 0, lines_max_frame = 0;

  for (uint16_t i = 0; i < nframes; i++) {
    const struct GoldenFrame *g = &gf[i];
    oscar_in0 = g->in0;
    oscar_idle_sub_override = (int16_t)g->idle_sub;
    oscar_idle_override = (int16_t)g->idle_ee28;
    uint16_t l0 = read_beam();
    oscar_run_frame();
    uint16_t l1 = read_beam();
    int16_t dl = (int16_t)(l1 - l0);
    if (dl < 0) dl += 313;
    lines_sum += (uint16_t)dl;
    if ((uint16_t)dl > lines_max) { lines_max = (uint16_t)dl; lines_max_frame = i; }

    oscar_ram[0x1D] = g->idle_eef7;

    uint32_t h_player = djb2(oscar_ram + 0x1E, 0x0D) ^ djb2(oscar_ram + 0x7B, 0x24);
    uint32_t h_shots  = djb2(oscar_ram + 0x9F, 0x10B);
    uint32_t h_eshots = djb2(oscar_ram + 0x1AA, 0x12C);
    uint32_t h_enem   = djb2(oscar_ram + 0x2D6, 0x1FE);
    uint32_t h_spr    = djb2(oscar_sprbuf, 2048);
    uint16_t px = ((uint16_t)oscar_ram[0x21] << 8) | oscar_ram[0x22];
    uint16_t py = ((uint16_t)oscar_ram[0x1E] << 8) | oscar_ram[0x1F];
    uint32_t score = ((uint32_t)oscar_ram[0] << 16) | ((uint32_t)oscar_ram[1] << 8) | oscar_ram[2];

    int ok = (oscar_scroll_x == g->sx && oscar_scroll_y == g->sy &&
              px == g->px && py == g->py &&
              oscar_ram[0x1C] == g->frame_count &&
              score == g->score &&
              h_player == g->h_player && h_shots == g->h_shots &&
              h_eshots == g->h_eshots && h_enem == g->h_enem &&
              h_spr == g->h_spr);
    if (ok) {
      matched++;
    } else {
      first_fail = i;
      fprintf(fo, "DIVERGED at frame %u:\n", (unsigned)i);
      fprintf(fo, "  scroll: got (%u,%u) exp (%u,%u)\n", oscar_scroll_x, oscar_scroll_y, g->sx, g->sy);
      fprintf(fo, "  player: got (%u,%u) exp (%u,%u) fc=%u/%u score=%06lx/%06lx\n",
              px, py, g->px, g->py, oscar_ram[0x1C], g->frame_count, (unsigned long)score, (unsigned long)g->score);
      fprintf(fo, "  h_player: %08lx / %08lx %s\n", (unsigned long)h_player, (unsigned long)g->h_player, h_player == g->h_player ? "OK" : "DIFF");
      fprintf(fo, "  h_shots : %08lx / %08lx %s\n", (unsigned long)h_shots,  (unsigned long)g->h_shots,  h_shots  == g->h_shots  ? "OK" : "DIFF");
      fprintf(fo, "  h_eshots: %08lx / %08lx %s\n", (unsigned long)h_eshots, (unsigned long)g->h_eshots, h_eshots == g->h_eshots ? "OK" : "DIFF");
      fprintf(fo, "  h_enem  : %08lx / %08lx %s\n", (unsigned long)h_enem,   (unsigned long)g->h_enem,   h_enem   == g->h_enem   ? "OK" : "DIFF");
      fprintf(fo, "  h_spr   : %08lx / %08lx %s\n", (unsigned long)h_spr,    (unsigned long)g->h_spr,    h_spr    == g->h_spr    ? "OK" : "DIFF");
      FILE *fd = fopen("fail_ram.bin", "wb");
      if (fd) { fwrite(oscar_ram, 1, 2048, fd); fwrite(oscar_sprbuf, 1, 2048, fd); fclose(fd); }
      break;
    }
  }
  fprintf(fo, "SUMMARY: %u / %u frames matched bit-for-bit (first_fail=%u)\n",
          (unsigned)matched, (unsigned)nframes, (unsigned)first_fail);
  fprintf(fo, "TIMING: avg %lu raster lines/tick, max %u at frame %u (OS ints on)\n",
          matched ? (unsigned long)(lines_sum / matched) : 0UL, (unsigned)lines_max, (unsigned)lines_max_frame);
  free(gf);
  fclose(fo);
  return 0;
}
