/*
 * q88h_boundary.c — PC88Behavior 計測ハーネス / ROM 境界の横断記録
 * 詳細は q88h_boundary.h を参照。
 */

#include <string.h>
#include <stdio.h>
#include <inttypes.h>
#include <stdlib.h>
#include <limits.h>
#include "q88h_clock.h"
#include "q88h_boundary.h"

static q88h_boundary_t g_boundary;
static FILE *timeline;
static uint64_t tl_limit, tl_count, tl_dropped, tl_id;
static uint32_t tl_frame;
static int tl_main_rom;
#define MR_CAP 65536u
typedef struct { uint16_t entry, addr; uint64_t count; int used; } mr_row;
static mr_row mr_rows[MR_CAP];
static FILE *mr_file;
static uint32_t mr_first, mr_last, mr_frame, mr_limit, mr_count;
static uint16_t mr_entry;
static int mr_active, mr_operand;
static uint64_t mr_dropped, mr_unattributed, mr_saturated;
int retro_q88h_main_read_open(const char *path, uint32_t first, uint32_t last, uint32_t limit)
{
  mr_file = fopen(path, "w");
  memset(mr_rows, 0, sizeof(mr_rows));
  mr_first = first; mr_last = last; mr_limit = limit; mr_frame = mr_count = 0;
  mr_active = mr_operand = 0; mr_dropped = mr_unattributed = mr_saturated = 0;
  return mr_file != NULL;
}
void retro_q88h_main_read_frame(uint32_t frame) { mr_frame = frame; }
void q88h_main_read_operand(int active) { mr_operand = active; }
void q88h_main_read_note(uint16_t addr, int is_main)
{
  uint32_t i, start;
  if (!mr_file || mr_operand || g_boundary.in_int || !tl_main_rom ||
      g_boundary.cur_class != Q88H_BND_ROM || addr < 0x8000 || !is_main ||
      mr_frame < mr_first || mr_frame > mr_last) return;
  if (!mr_active) { mr_unattributed++; return; }
  start = (((uint32_t)mr_entry * 65599u) ^ addr) % MR_CAP;
  for (i = 0; i < MR_CAP; i++) {
    mr_row *r = &mr_rows[(start + i) % MR_CAP];
    if (!r->used) {
      if (mr_count >= mr_limit) { mr_dropped++; return; }
      r->used = 1; r->entry = mr_entry; r->addr = addr; mr_count++;
    }
    if (r->entry == mr_entry && r->addr == addr) {
      if (r->count == UINT64_MAX) mr_saturated++; else r->count++;
      return;
    }
  }
  mr_dropped++;
}
int retro_q88h_main_read_close(void)
{
  uint32_t i; int failed;
  if (!mr_file) return 0;
  fprintf(mr_file, "# entry ram_address reads\n# limit=%u rows=%u dropped_reads=%" PRIu64 " unattributed_reads=%" PRIu64 " saturated_reads=%" PRIu64 "\n", mr_limit, mr_count, mr_dropped, mr_unattributed, mr_saturated);
  for (i = 0; i < MR_CAP; i++) if (mr_rows[i].used)
    fprintf(mr_file, "%04X %04X %" PRIu64 "\n", mr_rows[i].entry, mr_rows[i].addr, mr_rows[i].count);
  failed = ferror(mr_file); if (fclose(mr_file)) failed = 1; mr_file = NULL;
  return !failed;
}

/* 起動コードによるデータ読み。値は受け取らない。 */
typedef struct { uint64_t count, first; } boot_read_row;
static boot_read_row boot_rows[65536];
static FILE *boot_file;
static uint16_t boot_pc_first, boot_pc_last;
static uint64_t boot_seq, boot_saturated;
static int boot_fault;
int retro_q88h_boot_read_open(const char *path, uint16_t first, uint16_t last)
{
  boot_file = fopen(path, "w");
  if (!boot_file) return 0;
  memset(boot_rows, 0, sizeof(boot_rows));
  boot_pc_first = first; boot_pc_last = last; boot_seq = boot_saturated = 0;
  boot_fault = getenv("Q88H_BOOT_READ_FAULT") != NULL;
  return 1;
}
void q88h_boot_read_note(uint16_t pc, uint16_t addr, int is_main)
{
  boot_read_row *row;
  if (!boot_file || boot_fault || mr_operand || !is_main || pc < boot_pc_first || pc > boot_pc_last) return;
  row = &boot_rows[addr];
  if (boot_seq != UINT64_MAX) ++boot_seq; else ++boot_saturated;
  if (!row->count) row->first = boot_seq;
  if (row->count != UINT64_MAX) ++row->count; else ++boot_saturated;
}
int retro_q88h_boot_read_close(void)
{
  unsigned i; int failed;
  if (!boot_file) return 0;
  for (i = 0; i < 65536; ++i)
    if (boot_rows[i].count)
      fprintf(boot_file, "%04X %" PRIu64 " %" PRIu64 "\n", i, boot_rows[i].count, boot_rows[i].first);
  if (boot_saturated) fprintf(boot_file, "# counter saturated\n");
  failed = ferror(boot_file); if (fclose(boot_file)) failed = 1;
  boot_file = NULL;
  return !failed;
}

void q88h_timeline_main_rom(int is_main) { tl_main_rom = is_main; }
int retro_q88h_timeline_open(const char *path, uint64_t limit)
{
  timeline = fopen(path, "w");
  tl_limit = limit; tl_count = tl_dropped = tl_id = 0; tl_frame = 0;
  return timeline != NULL;
}
int retro_q88h_timeline_close(void)
{
  int failed;
  if (!timeline) return 0;
  if (tl_count >= tl_limit) fprintf(timeline, "# limit reached: dropped=%" PRIu64 "\n", tl_dropped);
  if (g_boundary.rs_dropped) fprintf(timeline, "# return tracking overflow: dropped=%u\n", g_boundary.rs_dropped);
  failed = ferror(timeline);
  if (fclose(timeline)) failed = 1;
  timeline = NULL;
  return !failed;
}
void retro_q88h_timeline_frame(uint32_t frame) { tl_frame = frame; }
static uint64_t tl_event(const char *kind, uint16_t target, uint64_t id)
{
  uint32_t clock;
  if (!timeline) return 0;
  clock = q88h_clock_tick();
  if (tl_count >= tl_limit) { tl_dropped++; return 0; }
  if (!id) id = ++tl_id;
  fprintf(timeline, "%u %u %04X %s %" PRIu64 "\n", tl_frame, clock, target, kind, id);
  tl_count++;
  return id;
}
void q88h_timeline_accept(void) { tl_event("accept", 0, 0); }


static q88h_boundary_t *ensure( q88h_boundary_t *b )
{
  if( b->magic != Q88H_BOUNDARY_MAGIC ){
    memset( b, 0, sizeof(*b) );
    b->magic      = Q88H_BOUNDARY_MAGIC;
    b->version    = Q88H_BOUNDARY_VERSION;
    b->last_class = Q88H_BND_NONE;   /* 起動直後は「どこ由来でもない」 */
    b->cur_class  = Q88H_BND_NONE;
  }
  return b;
}

q88h_boundary_t *retro_q88h_boundary( void ) { return ensure( &g_boundary ); }

void retro_q88h_boundary_reset( void )
{
  uint8_t enabled = g_boundary.magic == Q88H_BOUNDARY_MAGIC ? g_boundary.enabled : 0;
  uint8_t fault   = g_boundary.magic == Q88H_BOUNDARY_MAGIC ? g_boundary.fault   : 0;

  memset( &g_boundary, 0, sizeof(g_boundary) );
  ensure( &g_boundary );
  g_boundary.enabled = enabled;
  g_boundary.fault   = fault;
}

void retro_q88h_boundary_set_enabled( int enabled )
{
  ensure( &g_boundary )->enabled = enabled ? 1 : 0;
}

void retro_q88h_boundary_set_fault( int fault )
{
  ensure( &g_boundary )->fault = (uint8_t)fault;
}

int q88h_boundary_class_filter( const q88h_boundary_t *b, int cls )
{
  if( b->fault == Q88H_BND_FAULT_CLASS_RAM ) return Q88H_BND_RAM;
  return cls;
}

/* 期待戻り番地を積む。溢れたら最古を捨てて数える。 */
static void rs_push( q88h_boundary_t *b, uint16_t ret, uint16_t sp_after,
                     uint16_t target, uint64_t id )
{
  if( b->rs_n >= Q88H_BND_RS_DEPTH ){
    memmove( &b->rs[0], &b->rs[1], sizeof(b->rs[0]) * (Q88H_BND_RS_DEPTH - 1) );
    b->rs_n = Q88H_BND_RS_DEPTH - 1;
    b->rs_dropped++;
  }
  b->rs[ b->rs_n ].ret      = ret;
  b->rs[ b->rs_n ].sp_after = sp_after;
  b->rs[ b->rs_n ].target   = target;
  b->rs[ b->rs_n ].timeline_id = id;
  b->rs_n++;
}

void q88h_boundary_on_instr( q88h_boundary_t *b, uint16_t addr, int cls,
                             uint16_t sp, uint16_t top, uint16_t fault_reg )
{
  int was_int = b->int_pending;
  if (mr_file) {
    if (cls == Q88H_BND_ROM && b->last_class == Q88H_BND_RAM && tl_main_rom && addr < 0x8000) {
      mr_entry = addr; mr_active = 1;
    } else if (cls != Q88H_BND_ROM) mr_active = 0;
  }


  b->n_instr[cls]++;
  b->int_pending = 0;

  if( cls == Q88H_BND_ROM && b->last_class == Q88H_BND_RAM ){
    /* RAM → ROM の横断。 */
    int is_call;

    b->x_total[addr]++;
    if( was_int ){
      /* 割り込み受理直後。受理は SP を2減らして戻り番地を積む（呼び出し型の一種）。
       * 戻り番地は積まれた語そのもの（割り込まれた命令の次の番地で、
       * 直前の RAM 命令の「近く」とは限らない）。 */
      is_call = ( sp == (uint16_t)(b->int_sp - 2) );
      if( is_call ) b->x_int[addr]++;
    }else{
      /* 呼び出し型: SP がちょうど2減り、スタック先頭が直前の命令の
       * 直後（CALL nn / RST の次の番地 = 先頭+1〜+4）を指す。 */
      is_call = ( sp == (uint16_t)(b->last_sp - 2)
                  && (uint16_t)(top - b->last_pc) >= 1
                  && (uint16_t)(top - b->last_pc) <= 4 );
    }
    {
    uint64_t id = tl_main_rom ? tl_event(was_int ? "int" : (is_call ? "call" : "jump"), addr, 0) : 0;
    if( is_call ){
      b->x_call[addr]++;
      rs_push( b, top, sp, addr, id );
    }else{
      b->x_jump[addr]++;
    }
    }
    if( b->fault == Q88H_BND_FAULT_LEAK_REG && !b->leak_valid ){
      /* 故障注入: レジスタ値を1つ控え、出力に混ぜさせる（検出力の確認用） */
      b->leak_value = fault_reg;
      b->leak_valid = 1;
    }
  }else if( cls == Q88H_BND_RAM && b->last_class == Q88H_BND_ROM
            && b->fault != Q88H_BND_FAULT_NO_RETURN ){
    /* ROM → RAM。期待した戻り番地・SP へ戻ってきたか。
     * 上から探し、見つかった段より上（戻らなかった呼び出し）は捨てる。 */
    uint32_t i = b->rs_n;
    while( i > 0 ){
      i--;
      if( b->rs[i].ret == addr && (uint16_t)(b->rs[i].sp_after + 2) == sp ){
        b->x_ret[ b->rs[i].target ]++;
        if (b->rs[i].timeline_id) tl_event("ret", b->rs[i].target, b->rs[i].timeline_id);
        b->rs_n = i;
        break;
      }
    }
  }

  b->cur_class  = (uint8_t)cls;
  b->last_class = (uint8_t)cls;
  b->last_pc    = addr;
  b->last_sp    = sp;
}

void q88h_boundary_int_begin( q88h_boundary_t *b, uint16_t sp )
{
  b->in_int      = 1;
  b->int_pending = 1;
  b->int_sp      = sp;
}

void q88h_boundary_int_end( q88h_boundary_t *b )
{
  b->in_int = 0;
}

void q88h_boundary_on_read( q88h_boundary_t *b, uint16_t addr, int addr_cls )
{
  if( b->in_int ) return;
  if( addr_cls == Q88H_BND_ROM ){
    /* b. RAM 由来の命令が ROM 由来の番地をデータとして読んだ */
    if( b->cur_class == Q88H_BND_RAM ) b->rom_read[addr]++;
  }else if( addr_cls == Q88H_BND_RAM ){
    /* 実行中の命令の先頭 +1〜+3 の読みは、命令のオペランド(即値・番地・変位)。
     * 命令長は接頭つきで最大4バイト(DD CB d op)で、先頭〜+0 は fetch が読むので
     * mem_read に来るのは +1〜+3 まで。データではないので c に数えない
     * (数えると ROM が写したコード領域全体が「共有」になる)。 */
    if( (uint16_t)(addr - b->last_pc) >= 1 && (uint16_t)(addr - b->last_pc) <= 3 ) return;
    /* c. RAM 番地の読み */
    if( b->cur_class == Q88H_BND_ROM )      b->shared[Q88H_BND_ROM_READ][addr]++;
    else if( b->cur_class == Q88H_BND_RAM ) b->shared[Q88H_BND_RAM_READ][addr]++;
  }
}

void q88h_boundary_on_write( q88h_boundary_t *b, uint16_t addr )
{
  if( b->in_int ) return;
  if( b->cur_class == Q88H_BND_ROM )      b->shared[Q88H_BND_ROM_WRITE][addr]++;
  else if( b->cur_class == Q88H_BND_RAM ) b->shared[Q88H_BND_RAM_WRITE][addr]++;
}
