#!/usr/bin/env python3
"""Static MC6809 -> MC68000 transcoder for Psycho-Nics Oscar (main + sub CPUs).

usage: trans6809.py <romdir> <symfile> <cov.pkl> <outdir>

Reads the labelled, jump-table-resolved disassemblies from annotate.py and emits:
  <outdir>/game_main.s   transcoded main CPU (du10) + jump tables + ROM data
  <outdir>/game_sub.s    transcoded sub CPU (du11) + jump tables + ROM data
  <outdir>/game_banks.s  ed09 banked map ROM (64KB, 4 x 16KB banks)

Register convention (preserved across main and sub; interrupts off on A500):
  d0.b  6809 A
  d1.b  6809 B
  d3.w  6809 X (16-bit virtual address)
  d4.w  6809 Y (16-bit virtual address)
  d5.w  6809 U (16-bit virtual address)
  d2, d6, d7  scratch (d7 also used for temporary SR save/restore)
  a3    6809 S data stack pointer (32-bit pointer inside oscar_ram)
  a4    oscar_ram ($0000-$3FFF, 16KB virtual arcade RAM)
  a5    active ROM high base ($8000-$FFFF: accessed via signed d16(a5) / (a5,d2.w))
  a6    active ROM low base  ($4000-$7FFF: accessed via signed d16(a6) / (a6,d2.w))
  a7    68000 hardware call stack (bsr/jsr/rts only)

All 16-bit virtual memory loads/stores use two byte operations so odd addresses
(e.g. 25-byte helper/enemy_shot records, LEAS -25,S) never trap on 68000.
"""
import sys, os, re, pickle, collections
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import annotate as AN
import dis6809 as D

# 6809 condition-code effects (approximate conservative liveness for optimal codegen)
# Flags we care about: 'N', 'Z', 'V', 'C', 'X', 'H'
# Note: on 68000, X mirrors 6809 C for ADC/SBC/ROL/ROR/DAA.
BR_FLAGS = {
    'BEQ': {'Z'}, 'BNE': {'Z'}, 'LBEQ': {'Z'}, 'LBNE': {'Z'},
    'BMI': {'N'}, 'BPL': {'N'}, 'LBMI': {'N'}, 'LBPL': {'N'},
    'BVS': {'V'}, 'BVC': {'V'}, 'LBVS': {'V'}, 'LBVC': {'V'},
    'BCC': {'C'}, 'BCS': {'C'}, 'LBCC': {'C'}, 'LBCS': {'C'},
    'BHI': {'C', 'Z'}, 'BLS': {'C', 'Z'}, 'LBHI': {'C', 'Z'}, 'LBLS': {'C', 'Z'},
    'BGE': {'N', 'V'}, 'BLT': {'N', 'V'}, 'LBGE': {'N', 'V'}, 'LBLT': {'N', 'V'},
    'BGT': {'N', 'Z', 'V'}, 'BLE': {'N', 'Z', 'V'}, 'LBGT': {'N', 'Z', 'V'}, 'LBLE': {'N', 'Z', 'V'},
}
OP_READ_FLAGS = {
    'ADCA': {'X'}, 'ADCB': {'X'}, 'SBCA': {'X'}, 'SBCB': {'X'},
    'ROLA': {'X'}, 'ROLB': {'X'}, 'ROL': {'X'},
    'RORA': {'X'}, 'RORB': {'X'}, 'ROR': {'X'},
    'DAA': {'X', 'H'},
}
OP_WRITE_FLAGS = {
    'ADDA': {'N','Z','V','C','X','H'}, 'ADDB': {'N','Z','V','C','X','H'},
    'ADCA': {'N','Z','V','C','X','H'}, 'ADCB': {'N','Z','V','C','X','H'},
    'SUBA': {'N','Z','V','C','X'}, 'SUBB': {'N','Z','V','C','X'},
    'SBCA': {'N','Z','V','C','X'}, 'SBCB': {'N','Z','V','C','X'},
    'CMPA': {'N','Z','V','C'}, 'CMPB': {'N','Z','V','C'},
    'ADDD': {'N','Z','V','C','X'}, 'SUBD': {'N','Z','V','C','X'},
    'CMPD': {'N','Z','V','C'}, 'CMPX': {'N','Z','V','C'}, 'CMPY': {'N','Z','V','C'},
    'CMPU': {'N','Z','V','C'}, 'CMPS': {'N','Z','V','C'},
    'NEGA': {'N','Z','V','C','X'}, 'NEGB': {'N','Z','V','C','X'}, 'NEG': {'N','Z','V','C','X'},
    'COMA': {'N','Z','V','C','X'}, 'COMB': {'N','Z','V','C','X'}, 'COM': {'N','Z','V','C','X'},
    'LSLA': {'N','Z','V','C','X'}, 'LSLB': {'N','Z','V','C','X'}, 'LSL': {'N','Z','V','C','X'},
    'ASRA': {'N','Z','C','X'}, 'ASRB': {'N','Z','C','X'}, 'ASR': {'N','Z','C','X'},
    'LSRA': {'N','Z','C','X'}, 'LSRB': {'N','Z','C','X'}, 'LSR': {'N','Z','C','X'},
    'ROLA': {'N','Z','V','C','X'}, 'ROLB': {'N','Z','V','C','X'}, 'ROL': {'N','Z','V','C','X'},
    'RORA': {'N','Z','C','X'}, 'RORB': {'N','Z','C','X'}, 'ROR': {'N','Z','C','X'},
    'CLRA': {'N','Z','V','C','X'}, 'CLRB': {'N','Z','V','C','X'}, 'CLR': {'N','Z','V','C','X'},
    'DAA':  {'N','Z','C','X'},
    'MUL':  {'Z','C','X'},
    'INCA': {'N','Z','V'}, 'INCB': {'N','Z','V'}, 'INC': {'N','Z','V'},
    'DECA': {'N','Z','V'}, 'DECB': {'N','Z','V'}, 'DEC': {'N','Z','V'},
    'TSTA': {'N','Z','V'}, 'TSTB': {'N','Z','V'}, 'TST': {'N','Z','V'},
    'ANDA': {'N','Z','V'}, 'ANDB': {'N','Z','V'},
    'ORA':  {'N','Z','V'}, 'ORB':  {'N','Z','V'},
    'EORA': {'N','Z','V'}, 'EORB': {'N','Z','V'},
    'BITA': {'N','Z','V'}, 'BITB': {'N','Z','V'},
    'LDA':  {'N','Z','V'}, 'LDB':  {'N','Z','V'}, 'LDD': {'N','Z','V'},
    'LDX':  {'N','Z','V'}, 'LDY':  {'N','Z','V'}, 'LDU': {'N','Z','V'}, 'LDS': {'N','Z','V'},
    'STA':  {'N','Z','V'}, 'STB':  {'N','Z','V'}, 'STD': {'N','Z','V'},
    'STX':  {'N','Z','V'}, 'STY':  {'N','Z','V'}, 'STU': {'N','Z','V'}, 'STS': {'N','Z','V'},
    'SEX':  {'N','Z','V'},
    'LEAX': {'Z'}, 'LEAY': {'Z'},
}

ALL_FLAGS = {'N', 'Z', 'V', 'C', 'X', 'H'}


def compute_liveness(code, subs):
    """Inter-procedural backward dataflow analysis of live 6809 flags."""
    addrs = sorted(code)
    aset = set(addrs)
    # Map each address to its owning routine (most recent sub entry <= a)
    owner = {}
    cur = None
    for a in addrs:
        if a in subs: cur = a
        owner[a] = cur

    succ = {}
    callers_after = collections.defaultdict(list)
    for a in addrs:
        n, text, flow, tg, dref = code[a]
        s = []
        if flow == 'next':
            if a + n in aset: s.append(a + n)
        elif flow == 'cond':
            if a + n in aset: s.append(a + n)
            for t in tg:
                if t in aset: s.append(t)
        elif flow == 'jump':
            for t in tg:
                if t in aset: s.append(t)
        elif flow == 'call':
            if a + n in aset:
                s.append(a + n)
                for t in tg:
                    callers_after[t].append(a + n)
        succ[a] = s

    live_in = {a: set() for a in addrs}
    live_out = {a: set() for a in addrs}

    # Fixed-point iteration including return flags propagated from call sites!
    changed = True
    while changed:
        changed = False
        # Compute flags live after calls to each routine
        ret_flags = {}
        for sub_a in subs:
            rf = set()
            for ret_site in callers_after.get(sub_a, ()):
                rf |= live_in[ret_site]
            # Indirect-called routines (in jump tables): conservatively keep N,Z if any indirect JSR needs flags
            ret_flags[sub_a] = rf

        for a in reversed(addrs):
            n, text, flow, tg, dref = code[a]
            mn = text.split()[0]
            out_s = set()
            if flow == 'stop':
                out_s = set(ret_flags.get(owner[a], ()))
            elif flow == 'ijump':
                out_s = {'N', 'Z', 'V', 'C', 'X'}
            elif flow == 'call':
                # Assume callee may clobber all flags; caller's post-call flags were propagated to callee's RTS
                out_s = set()
                # Check if target is indirect JSR (not in tg): conservatively assume callee might consume flags? No.
            else:
                for s in succ[a]:
                    out_s |= live_in[s]
            use_s = set(BR_FLAGS.get(mn, ())) | set(OP_READ_FLAGS.get(mn, ()))
            def_s = set(OP_WRITE_FLAGS.get(mn, ()))
            in_s = use_s | (out_s - def_s)
            if out_s != live_out[a] or in_s != live_in[a]:
                live_out[a] = out_s
                live_in[a] = in_s
                changed = True
    return live_in, live_out


def parse_arg(arg):
    """Parse dis6809 operand text into structured form."""
    if not arg:
        return ('inh', None)
    if arg.startswith('#$'):
        return ('imm', int(arg[2:], 16))
    if arg.startswith('<$'):
        return ('dir', int(arg[2:], 16))
    if arg.startswith('$') and ',' not in arg:
        return ('ext', int(arg[1:], 16))
    indirect = False
    inner = arg
    if inner.startswith('[') and inner.endswith(']'):
        indirect = True
        inner = inner[1:-1]
    # Indexed patterns
    m = re.fullmatch(r',([XYUS])(\+\+|\+)', inner)
    if m:
        return ('idx_post', (m.group(1), len(m.group(2)), indirect))
    m = re.fullmatch(r',(--|-)([XYUS])', inner)
    if m:
        return ('idx_pre', (m.group(2), len(m.group(1)), indirect))
    m = re.fullmatch(r',([XYUS])', inner)
    if m:
        return ('idx_off', (m.group(1), 0, indirect))
    m = re.fullmatch(r'(-?\d+),([XYUS])', inner)
    if m:
        return ('idx_off', (m.group(2), int(m.group(1)), indirect))
    m = re.fullmatch(r'\$([0-9A-Fa-f]+),([XYUS])', inner)
    if m:
        v = int(m.group(1), 16)
        if v >= 0x8000: v -= 0x10000
        return ('idx_off', (m.group(2), v, indirect))
    m = re.fullmatch(r'([ABD]),([XYUS])', inner)
    if m:
        return ('idx_reg', (m.group(2), m.group(1), indirect))
    m = re.fullmatch(r'\$([0-9A-Fa-f]+),PCR', inner)
    if m:
        return ('idx_pcr', (int(m.group(1), 16), indirect))
    if indirect and re.fullmatch(r'\$([0-9A-Fa-f]+)', inner):
        return ('ext_ind', int(inner[1:], 16))
    return ('raw', arg)


REG16_MAP = {'X': 'd3', 'Y': 'd4', 'U': 'd5'}


def compute_ram_regs(which, code, subs, jtabs, tables, site_tables):
    """Sound forward dataflow analysis: determine at each instruction whether X or Y
    is guaranteed to hold a RAM address (< $4000) or ROM address (>= rom_lo).
    Lattice: 0 = BOT (unvisited), 1 = RAM, 2 = ROM, 3 = TOP (unknown/mixed).
    """
    addrs = sorted(code)
    aset = set(addrs)
    rom_lo = 0x8000 if which == 'main' else 0x4000

    def join_dom(a, b):
        if a == 0: return b
        if b == 0: return a
        return a if a == b else 3

    # Resolve exact jump-table target sets for every indirect JMP/JSR site
    jtab_targets = {}
    for a, info in site_tables.items():
        tab_addr = info[1]
        jtab_targets[a] = [e for e in jtabs.get(tab_addr, ()) if e is not None and e in aset]

    succ = {a: [] for a in addrs}
    for a in addrs:
        n, text, flow, tg, dref = code[a]
        if flow in ('next', 'call'):
            if a + n in aset: succ[a].append(a + n)
        elif flow == 'cond':
            if a + n in aset: succ[a].append(a + n)
            for t in tg:
                if t in aset: succ[a].append(t)
        elif flow == 'jump':
            for t in tg:
                if t in aset: succ[a].append(t)

    # Identify owning routine for each address
    owner = {}
    cur = None
    for a in addrs:
        if a in subs: cur = a
        owner[a] = cur
    sub_insns = collections.defaultdict(list)
    for a in addrs:
        if owner[a] is not None: sub_insns[owner[a]].append(a)

    # Precompute reachable non-call CFG and stops for every callable entry (handles cross-routine tail jumps!)
    jtab_all_entries = set()
    for tab_a, ents in jtabs.items():
        for e in ents:
            if e and e in aset: jtab_all_entries.add(e)
    if which == 'sub':
        ext_roots = {0x4000, 0x4017, 0x4061, 0x4074, 0x407F}
    else:
        ext_roots = {0x8000, 0x80DC, 0x81D1, 0x8205, 0x826C, 0x82E4, 0x831F, 0x88DE, 0x897F, 0xF804, 0xF859}
    all_entries = (subs | jtab_all_entries | ext_roots) & aset

    entry_vis = {}
    stop_to_entries = collections.defaultdict(list)
    for entry in all_entries:
        vis = set(); q = [entry]
        while q:
            ia = q.pop()
            if ia in vis or ia not in aset: continue
            vis.add(ia)
            n, t, fl, tg, _ = code[ia]
            if fl == 'stop':
                stop_to_entries[ia].append(entry)
                continue
            if fl in ('next', 'call', 'cond') and ia + n in aset:
                q.append(ia + n)
            if fl in ('cond', 'jump'):
                for dst in tg:
                    if dst in aset: q.append(dst)
            elif fl == 'ijump' and ia in jtab_targets:
                for dst in jtab_targets[ia]:
                    q.append(dst)
        entry_vis[entry] = vis

    # Compute direct + resolved-jtab callees and register preservation (pres_x / pres_y) over full entry_vis!
    sub_callees = collections.defaultdict(set)
    sub_has_icall = set()
    sub_mod_x = set()
    sub_mod_y = set()
    sub_saved_x = set()
    sub_saved_y = set()
    sub_writes_u = set()
    for sa in all_entries:
        vis = entry_vis[sa]
        first_t = code[sa][1]
        saved_x = first_t.startswith('PSHS') and 'X' in first_t.split()[1].split(',')
        saved_y = first_t.startswith('PSHS') and 'Y' in first_t.split()[1].split(',')
        stops = []
        for ia in vis:
            t = code[ia][1]; mn = t.split()[0]; fl = code[ia][2]; tg = code[ia][3]
            if fl == 'stop':
                stops.append(ia)
            if fl == 'call' and tg:
                sub_callees[sa].add(tg[0])
            elif mn == 'JSR' and ia in jtab_targets:
                for dst in jtab_targets[ia]:
                    sub_callees[sa].add(dst)
            elif (fl == 'ijump' or mn == 'JSR') and ia not in jtab_targets:
                sub_has_icall.add(sa)
            if mn in ('LDX','LEAX','ABX') or (mn in ('TFR','EXG') and 'X' in t) or (mn == 'PULS' and 'X' in t) or (',X+' in t or ',-X' in t or ',--X' in t):
                sub_mod_x.add(sa)
            if mn in ('LDY','LEAY') or (mn in ('TFR','EXG') and 'Y' in t) or (mn == 'PULS' and 'Y' in t) or (',Y+' in t or ',-Y' in t or ',--Y' in t):
                sub_mod_y.add(sa)
            if ',U' in t and mn in ('STA','STB','STD','STX','STY','STU','STS','CLR','INC','DEC','NEG','COM','LSL','LSR','ASR','ROL','ROR'):
                sub_writes_u.add(sa)
            if mn in ('LEAU', 'LDU'):
                sub_writes_u.add(sa)
        def restores_reg(ia, reg):
            t = code[ia][1]
            if t.startswith('PULS') and reg in t.split()[1].split(','):
                return True
            if t == 'RTS':
                # Check if immediately preceded in vis by PULS ..reg..
                idx_a = addrs.index(ia) if ia in code else -1
                if idx_a > 0:
                    pa = addrs[idx_a - 1]
                    if pa in vis and pa + code[pa][0] == ia and code[pa][2] == 'next':
                        pt = code[pa][1]
                        if pt.startswith('PULS') and reg in pt.split()[1].split(','):
                            return True
            return False
        if saved_x and stops and sa not in sub_has_icall and all(restores_reg(ia, 'X') for ia in stops):
            sub_saved_x.add(sa)
        if saved_y and stops and sa not in sub_has_icall and all(restores_reg(ia, 'Y') for ia in stops):
            sub_saved_y.add(sa)

    # Greatest fixed point for register preservation
    pres_x = set(sub_saved_x) | {sa for sa in all_entries if sa not in sub_mod_x and sa not in sub_has_icall}
    pres_y = set(sub_saved_y) | {sa for sa in all_entries if sa not in sub_mod_y and sa not in sub_has_icall}
    changed_p = True
    while changed_p:
        changed_p = False
        for sa in list(pres_x):
            if sa not in sub_saved_x and any(c not in pres_x for c in sub_callees[sa]):
                pres_x.remove(sa); changed_p = True
        for sa in list(pres_y):
            if sa not in sub_saved_y and any(c not in pres_y for c in sub_callees[sa]):
                pres_y.remove(sa); changed_p = True

    # Transitive U-write check (for preserving caller's u_in across U-clean callees)
    writes_u = set(sub_writes_u) | set(sub_has_icall)
    changed_u = True
    while changed_u:
        changed_u = False
        for sa in all_entries:
            if sa not in writes_u and any(c in writes_u for c in sub_callees[sa]):
                writes_u.add(sa); changed_u = True

    # Seed entry states using external roots + unreached subs; propagate inter-procedurally across direct & jtab calls!
    in_x = {a: 0 for a in addrs}
    in_y = {a: 0 for a in addrs}
    ram_x_entries = set()
    ram_y_entries = set()
    if which == 'sub':
        for tab_a, ents in jtabs.items():
            if tab_a not in (0x4092, 0x5FB2):
                for e in ents:
                    if e and e in aset: ram_x_entries.add(e)
    else:
        for tab_a in (0xB64B, 0xB6A3, 0xB6FB, 0xE5DD):
            for e in jtabs.get(tab_a, ()):
                if e and e in aset:
                    ram_x_entries.add(e)
                    ram_y_entries.add(e)
        for tab_a in (0x993D, 0x9AA3, 0x9AAD, 0xA1C8, 0xA3A2, 0xA8BF):
            for e in jtabs.get(tab_a, ()):
                if e and e in aset: ram_x_entries.add(e)

    ret_x = {e: 0 for e in all_entries}
    ret_y = {e: 0 for e in all_entries}

    # Find which subs have direct callers/jumps/jtab callers
    direct_reached = set()
    for a in addrs:
        n, text, flow, tg, dref = code[a]
        if flow == 'call':
            for t in tg:
                if t in aset: direct_reached.add(t)
        elif flow in ('jump', 'cond'):
            for t in tg:
                if t in aset: direct_reached.add(t)
        elif flow == 'next' and a + n in aset:
            direct_reached.add(a + n)
        if a in jtab_targets:
            for t in jtab_targets[a]:
                direct_reached.add(t)

    # Flow-sensitive U-frame RAM-slot tracking: u_in[a] = set of offsets guaranteed to hold RAM
    u_in = {a: set() for a in addrs}
    u_visited = set()
    if which == 'main':
        for tab_a in (0xB64B, 0xB6A3, 0xB6FB, 0xE5DD):
            for e in jtabs.get(tab_a, ()):
                if e and e in aset:
                    u_in[e] = {3}
                    u_visited.add(e)

    # Per-instruction PSHS/PULS stack tracking inside pshs_safe routines
    pshs_safe = set()
    for sa, ial in sub_insns.items():
        ok = True
        for ia in ial:
            t = code[ia][1]; mn = t.split()[0]
            if mn == 'LEAS' or (',S' in t and mn not in ('PSHS', 'PULS')):
                ok = False; break
        if ok:
            pshs_safe.add(sa)
    # s_in[a]: None = BOT (unvisited), 'TOP' = mismatched/unknown, or tuple of (size_bytes, dom_state)
    s_in = {a: None for a in addrs}

    # Exact constant ROM addresses in X/Y (None=BOT, int=const addr >= rom_lo, -1=TOP)
    cx = {a: None for a in addrs}
    cy = {a: None for a in addrs}

    for a in all_entries:
        if a in ext_roots or a not in direct_reached:
            in_x[a] = 1 if a in ram_x_entries else 3
            in_y[a] = 1 if a in ram_y_entries else 3
            cx[a] = -1
            cy[a] = -1
            u_visited.add(a)
            s_in[a] = () if owner[a] in pshs_safe else 'TOP'

    def merge_const(cur, nv):
        if nv is None: return cur
        if cur is None: return nv
        if cur == nv: return cur
        return -1

    def merge_stack(cur, nv):
        if nv is None: return cur
        if cur is None: return nv
        if cur == 'TOP' or nv == 'TOP' or len(cur) != len(nv):
            return 'TOP'
        out = []
        for (sz1, d1), (sz2, d2) in zip(cur, nv):
            if sz1 != sz2: return 'TOP'
            out.append((sz1, join_dom(d1, d2)))
        return tuple(out)

    def prop_u(dst, nu):
        nonlocal changed
        if dst not in u_visited:
            u_in[dst] = set(nu)
            u_visited.add(dst)
            changed = True
        else:
            inter = u_in[dst] & nu
            if inter != u_in[dst]:
                u_in[dst] = inter
                changed = True

    def prop_dom(dst, nx, ny, ncx, ncy, ns):
        nonlocal changed
        jx = join_dom(in_x[dst], nx)
        jy = join_dom(in_y[dst], ny)
        if jx != in_x[dst]: in_x[dst] = jx; changed = True
        if jy != in_y[dst]: in_y[dst] = jy; changed = True
        mcx = merge_const(cx[dst], ncx)
        mcy = merge_const(cy[dst], ncy)
        if mcx != cx[dst]: cx[dst] = mcx; changed = True
        if mcy != cy[dst]: cy[dst] = mcy; changed = True
        if ns is not None:
            ms = merge_stack(s_in[dst], ns)
            if ms != s_in[dst]: s_in[dst] = ms; changed = True

    changed = True
    while changed:
        changed = False
        for a in addrs:
            vx, vy = in_x[a], in_y[a]
            if vx == 0 and vy == 0: continue
            sa = owner[a]
            n, text, flow, tg, dref = code[a]
            parts = text.split(None, 1)
            mn = parts[0]
            arg = parts[1] if len(parts) > 1 else ''
            kind, val = parse_arg(arg)
            nx, ny = vx, vy
            ncx, ncy = cx[a], cy[a]
            nu = set(u_in[a])
            ns = s_in[a] if sa in pshs_safe else 'TOP'

            # Track flow-sensitive U-frame slots (off,U)
            if kind == 'idx_off' and val[0] == 'U' and not val[2]:
                uoff = val[1]
                if mn == 'STX':
                    nu.discard(uoff - 1); nu.discard(uoff); nu.discard(uoff + 1)
                    if vx == 1: nu.add(uoff)
                elif mn == 'STY':
                    nu.discard(uoff - 1); nu.discard(uoff); nu.discard(uoff + 1)
                    if vy == 1: nu.add(uoff)
                elif mn in ('STD', 'STU', 'STS'):
                    nu.discard(uoff - 1); nu.discard(uoff); nu.discard(uoff + 1)
                elif mn in ('STA','STB','CLR','INC','DEC','NEG','COM','LSL','LSR','ASR','ROL','ROR'):
                    nu.discard(uoff - 1); nu.discard(uoff)
            elif mn == 'LEAU':
                if kind == 'idx_off' and val[0] == 'U' and not val[2]:
                    off = val[1]
                    nu = {k - off for k in nu}
                else:
                    nu = set()
            elif mn == 'LDU':
                nu = set()
            elif ',U' in arg and mn in ('STA','STB','STD','STX','STY','STU','STS','CLR','INC','DEC','NEG','COM','LSL','LSR','ASR','ROL','ROR'):
                nu = set()

            # Track flow-sensitive PSHS/PULS stack within pshs_safe routines
            if mn == 'PSHS' and ns != 'TOP' and ns is not None:
                rs = arg.split(',') if arg else []
                st_l = list(ns)
                for r in ('PC', 'U', 'Y', 'X', 'DP', 'B', 'A', 'CC'):
                    if r not in rs: continue
                    if r == 'X': st_l.append((2, vx))
                    elif r == 'Y': st_l.append((2, vy))
                    elif r in ('U', 'PC'): st_l.append((2, 3))
                    else: st_l.append((1, 3))
                ns = tuple(st_l) if len(st_l) <= 12 else 'TOP'

            # Effects on X / Y and constant ROM values
            if mn == 'LDX':
                if kind == 'imm':
                    nx = 1 if val < 0x4000 else (2 if val >= rom_lo else 3)
                    ncx = val if val >= rom_lo else -1
                elif kind == 'idx_off' and val[0] == 'U' and not val[2] and val[1] in u_in[a]:
                    nx = 1; ncx = -1
                else:
                    nx = 3; ncx = -1
            elif mn == 'LDY':
                if kind == 'imm':
                    ny = 1 if val < 0x4000 else (2 if val >= rom_lo else 3)
                    ncy = val if val >= rom_lo else -1
                elif kind == 'idx_off' and val[0] == 'U' and not val[2] and val[1] in u_in[a]:
                    ny = 1; ncy = -1
                else:
                    ny = 3; ncy = -1
            elif mn == 'LEAX':
                ncx = -1
                if kind in ('idx_off', 'idx_reg', 'idx_post', 'idx_pre'):
                    src_r = val[0]
                    if src_r == 'X': nx = vx
                    elif src_r == 'Y': nx = vy
                    elif src_r in ('U', 'S'): nx = 1 if (which == 'sub' or a < 0xF8F3) else 3
                    else: nx = 3
                else:
                    nx = 3
            elif mn == 'LEAY':
                ncy = -1
                if kind in ('idx_off', 'idx_reg', 'idx_post', 'idx_pre'):
                    src_r = val[0]
                    if src_r == 'X': ny = vx
                    elif src_r == 'Y': ny = vy
                    elif src_r in ('U', 'S'): ny = 1 if (which == 'sub' or a < 0xF8F3) else 3
                    else: ny = 3
                else:
                    ny = 3
            elif mn == 'ABX':
                ncx = -1
            elif mn == 'TFR':
                r1, r2 = arg.split(',')
                sv = vx if r1 == 'X' else (vy if r1 == 'Y' else (1 if r1 in ('U','S') and (which == 'sub' or a < 0xF8F3) else 3))
                sc = cx[a] if r1 == 'X' else (cy[a] if r1 == 'Y' else -1)
                if r2 == 'X': nx = sv; ncx = sc
                elif r2 == 'Y': ny = sv; ncy = sc
            elif mn == 'EXG':
                r1, r2 = arg.split(',')
                if 'X' in (r1, r2): nx = 3; ncx = -1
                if 'Y' in (r1, r2): ny = 3; ncy = -1
            elif mn == 'PULS':
                rs = arg.split(',') if arg else []
                if ns != 'TOP' and ns is not None:
                    st_l = list(ns)
                    ok_pop = True
                    for r in ('CC', 'A', 'B', 'DP', 'X', 'Y', 'U'):
                        if r not in rs: continue
                        need_sz = 2 if r in ('X', 'Y', 'U') else 1
                        if not st_l or st_l[-1][0] != need_sz:
                            ok_pop = False; break
                        _, dom = st_l.pop()
                        if r == 'X': nx = dom; ncx = -1
                        elif r == 'Y': ny = dom; ncy = -1
                    if not ok_pop:
                        ns = 'TOP'
                        if 'X' in rs: nx = 3; ncx = -1
                        if 'Y' in rs: ny = 3; ncy = -1
                    else:
                        ns = tuple(st_l)
                else:
                    if 'X' in rs: nx = 3; ncx = -1
                    if 'Y' in rs: ny = 3; ncy = -1
            elif flow == 'call':
                t = tg[0] if tg else None
                if t in aset:
                    prop_dom(t, vx, vy, -1, -1, () if owner[t] in pshs_safe else 'TOP')
                    if t not in writes_u:
                        prop_u(t, nu)
                    else:
                        prop_u(t, set())
                    nx = vx if t in pres_x else ret_x.get(t, 3)
                    ny = vy if t in pres_y else ret_y.get(t, 3)
                    if t not in pres_x: ncx = -1
                    if t not in pres_y: ncy = -1
                    if t in writes_u: nu = set()
                else:
                    nx = 3; ny = 3; ncx = -1; ncy = -1; nu = set()
            elif mn == 'JSR' and a in jtab_targets:
                tlist = jtab_targets[a]
                post_x = 0
                post_y = 0
                all_u_clean = True
                for t in tlist:
                    prop_dom(t, vx, vy, -1, -1, () if owner[t] in pshs_safe else 'TOP')
                    if t in writes_u: all_u_clean = False
                    post_x = join_dom(post_x, vx if t in pres_x else ret_x.get(t, 3))
                    post_y = join_dom(post_y, vy if t in pres_y else ret_y.get(t, 3))
                if which == 'main' and a in (0xB5C8, 0xB5E9, 0xB617, 0xE591):
                    nu = {k for k in nu if k == 3}
                elif not all_u_clean:
                    nu = set()
                nx = post_x
                ny = post_y
                ncx = -1; ncy = -1
            elif mn == 'JSR':
                nx = 3; ny = 3; ncx = -1; ncy = -1; nu = set()
            elif flow == 'ijump' and a in jtab_targets:
                for t in jtab_targets[a]:
                    prop_dom(t, vx, vy, -1, -1, () if owner[t] in pshs_safe else 'TOP')
            else:
                if kind in ('idx_post', 'idx_pre'):
                    if val[0] == 'X': ncx = -1
                    elif val[0] == 'Y': ncy = -1

            # Update return-value domain if this instruction returns from one or more entries
            if flow == 'stop' and a in stop_to_entries:
                for ent in stop_to_entries[a]:
                    jrx = join_dom(ret_x[ent], nx)
                    jry = join_dom(ret_y[ent], ny)
                    if jrx != ret_x[ent]: ret_x[ent] = jrx; changed = True
                    if jry != ret_y[ent]: ret_y[ent] = jry; changed = True

            for s in succ[a]:
                s_ns = ns if owner[s] == sa else 'TOP'
                prop_dom(s, nx, ny, ncx, ncy, s_ns)
                prop_u(s, nu)

    ram_x = {a for a, v in in_x.items() if v == 1}
    ram_y = {a for a, v in in_y.items() if v == 1}
    rom_x = {a for a, v in in_x.items() if v == 2}
    rom_y = {a for a, v in in_y.items() if v == 2}
    const_x = {a: v for a, v in cx.items() if isinstance(v, int) and v >= rom_lo}
    const_y = {a: v for a, v in cy.items() if isinstance(v, int) and v >= rom_lo}
    return ram_x, ram_y, rom_x, rom_y, const_x, const_y


class Transcoder:
    def __init__(self, which, st, mem):
        self.which = which
        self.pfx = 'm' if which == 'main' else 's'
        self.st = st
        self.mem = mem
        self.code = st['code']
        self.syms = st['syms']
        self.tables = st['tables']
        self.live_in, self.live_out = compute_liveness(self.code, st['subs'])
        self.out = []
        self.uid = 0
        self.cur_addr = 0
        self.jtabs = {}  # tab_addr -> (label, list_of_targets)
        self._prepare_jtabs()
        self.ram_x, self.ram_y, self.rom_x, self.rom_y, self.const_x, self.const_y = compute_ram_regs(
            which, self.code, st['subs'], self.jtabs, self.tables, self.site_tables)
        self._sorted_addrs = sorted(self.code)
        self._addr_idx = {a: i for i, a in enumerate(self._sorted_addrs)}
        self._hud_dirty_marked = False
        self._prepare_peepholes()
        self._build_paged_rom()

    def _prepare_peepholes(self):
        """Identify branch targets and sound multi-instruction fusions (shifts, dead JSR [1,U] loads, LDA #$20; MUL)."""
        btargets = set(self.st['subs'])
        for a, (n, text, flow, tg, dref) in self.code.items():
            for t in tg:
                btargets.add(t)
        for ents in self.jtabs.values():
            for e in ents:
                if e is not None: btargets.add(e)
        self.branch_targets = btargets
        self.fused_shift = {}    # start_addr -> (op68, reg, count)
        self.skip_insns = set()  # addresses absorbed into preceding fusion or dead lookup
        self.mul32_addrs = set() # LDA #$20 followed immediately by MUL with no live flags

        # 1. Consecutive LSR/ASR/LSL shift fusion on A/B (count 2..8)
        SHIFT_FUSE = {
            'LSRA': ('lsr.b', 'd0', False), 'LSRB': ('lsr.b', 'd1', False),
            'ASRA': ('asr.b', 'd0', False), 'ASRB': ('asr.b', 'd1', False),
            'LSLA': ('asl.b', 'd0', True),  'LSLB': ('asl.b', 'd1', True),
        }
        addrs = self._sorted_addrs
        i = 0
        while i < len(addrs):
            a = addrs[i]
            n, text, flow, tg, _ = self.code[a]
            if text in SHIFT_FUSE and flow == 'next' and not self._is_dead_selftest(a):
                op68, reg, is_asl = SHIFT_FUSE[text]
                run = [a]
                cur = a + n
                j = i + 1
                while len(run) < 8 and j < len(addrs) and addrs[j] == cur and cur not in btargets:
                    n2, text2, flow2, _, _ = self.code[cur]
                    if text2 != text or flow2 != 'next': break
                    run.append(cur)
                    cur += n2
                    j += 1
                if len(run) >= 2:
                    if not is_asl or 'V' not in self.live_out[run[-1]]:
                        self.fused_shift[a] = (op68, reg, len(run))
                        for sa in run[1:]:
                            self.skip_insns.add(sa)
                        i = j
                        continue
            i += 1

        # 2. LDA #$20 immediately followed by MUL with no live flags -> shift fast-path!
        for i, a in enumerate(addrs[:-1]):
            n, text, flow, _, _ = self.code[a]
            nxt = addrs[i + 1]
            if text == 'LDA   #$20' and flow == 'next' and nxt == a + n and nxt not in btargets:
                if self.code[nxt][1] == 'MUL' and not self.live_out[nxt]:
                    self.mul32_addrs.add(a)
                    self.skip_insns.add(nxt)

        # 3. Dead 6809 jump-address table lookup right before the 4 JSR [1,U] sites in main
        #    (None of B64B/B6A3/B6FB/E5DD read 1,U, 2,U, A, or B; JSR [1,U] dispatches via 1,Y/2,Y!)
        if self.which == 'main':
            for skip_a in (
                0xB5B7, 0xB5B9, 0xB5BA, 0xB5BF, 0xB5C2, 0xB5C4, 0xB5C6,
                0xB5D8, 0xB5DA, 0xB5DB, 0xB5E0, 0xB5E3, 0xB5E5, 0xB5E7,
                0xB606, 0xB608, 0xB609, 0xB60E, 0xB611, 0xB613, 0xB615,
                0xE582, 0xE583, 0xE588, 0xE58B, 0xE58D, 0xE58F,
            ):
                self.skip_insns.add(skip_a)
            # map_cell_at ($926F..$92A8): replaced by bit-exact 68000 fast-path at $926F!
            # shots_update ($9901..$993C) + helpers ($997B, $99EC, $9F8F): bit-exact 68000 fast-paths!
            # helpers_update ($A154..$A1C7): bit-exact 68000 fast-path!
            # map_edges copy ($A4A0..$A4DC, $A51E..$A56A): bit-exact 68000 fast-paths!
            # hit_enemies ($A68D..$A758, $A807..$A82B, $A880..$A88C): bit-exact 68000 fast-path!
            # hit_enemy_shots ($AB73..$AC02): bit-exact 68000 fast-path!
            # sprites_shots ($ACB3..$ACFD, $AD7E..$ADD4, $AEF8..$AF03): bit-exact 68000 fast-path!
            # sprites_enemies ($B5A3..$B61D): bit-exact 68000 fast-path!
            # sprites_enemy_shots ($E577..$E5D6, $E5F7..$E61A): bit-exact 68000 fast-path!
            # sprites_sparks ($E83B..$E88C): bit-exact 68000 fast-path!
            for a in addrs:
                if 0x9053 <= a <= 0x90C8:
                    self.skip_insns.add(a)
                elif 0x9271 <= a <= 0x92A8:
                    self.skip_insns.add(a)
                elif 0x9903 <= a <= 0x993C:
                    self.skip_insns.add(a)
                elif 0x9952 <= a <= 0x997A or 0x9998 <= a <= 0x99C0 or 0x99C3 <= a <= 0x99EB:
                    self.skip_insns.add(a)
                elif 0x997D <= a <= 0x9995 or 0x99EE <= a <= 0x99FA or 0x9F91 <= a <= 0x9FE0:
                    self.skip_insns.add(a)
                elif 0xA156 <= a <= 0xA1C7:
                    self.skip_insns.add(a)
                elif (0xA1D6 <= a <= 0xA228) or (0xA22C <= a <= 0xA268) or (0xA26C <= a <= 0xA2F1):
                    self.skip_insns.add(a)
                elif 0xA4A3 <= a <= 0xA4DC or 0xA521 <= a <= 0xA56A:
                    self.skip_insns.add(a)
                elif 0xA68F <= a <= 0xA758 or 0xA807 <= a <= 0xA82B or a in (0xA883, 0xA886, 0xA88C):
                    self.skip_insns.add(a)
                elif 0xAB75 <= a <= 0xAC02 and (a < 0xABBA or a > 0xABCC):
                    self.skip_insns.add(a)
                elif (0xACB7 < a <= 0xACFD) or (0xAD7E <= a <= 0xADD4) or (0xAEFB <= a <= 0xAF03):
                    self.skip_insns.add(a)
                elif 0xAF10 <= a <= 0xAFDE:
                    self.skip_insns.add(a)
                elif 0xB305 <= a <= 0xB37D or 0xB390 <= a <= 0xB4FA:
                    self.skip_insns.add(a)
                elif 0xB547 <= a <= 0xB5A2:
                    self.skip_insns.add(a)
                elif 0xB5A7 <= a <= 0xB61D:
                    self.skip_insns.add(a)
                elif 0xB70F <= a <= 0xB78D:
                    self.skip_insns.add(a)
                elif 0xE57B <= a <= 0xE5D6 or 0xE5F9 <= a <= 0xE61A:
                    self.skip_insns.add(a)
                elif 0xE83F <= a <= 0xE88C:
                    self.skip_insns.add(a)
                # Skip vblank_wait ($EE1A..$EE26 and $EEF0..$EEF5) spin-waits + unused playfield/sprite palette cycling ($EE65..$EEBC);
                # keep $EE35..$EE64 which rotates Text Palette Group 0 ($3A02..$3A0F) for the arcade HUD red-text shimmer!
                elif 0xEE1C <= a <= 0xEE26 or 0xEE65 <= a <= 0xEEBC or 0xEEF2 <= a <= 0xEEF5:
                    self.skip_insns.add(a)
        else:
            # Sub CPU bit-exact 68000 fast-paths:
            #   enemies_update ($6263..$62F4), terrain_at ($C825..$C877),
            #   enemy_shots_update ($C891..$C8E5) + helpers ($C912, $CF46, $CF55),
            #   shots_hit_enemies ($D132..$D1AE), sparks_update ($D3CD..$D436)
            for a in addrs:
                if 0x5E21 <= a <= 0x5E42:
                    self.skip_insns.add(a)
                elif 0x6265 <= a <= 0x62F4:
                    self.skip_insns.add(a)
                elif 0xC827 <= a <= 0xC877:
                    self.skip_insns.add(a)
                elif 0xC893 <= a <= 0xC8E5:
                    self.skip_insns.add(a)
                elif 0xC914 <= a <= 0xC92C or 0xCF48 <= a <= 0xCF54 or 0xCF57 <= a <= 0xCF9B:
                    self.skip_insns.add(a)
                elif 0xCFFA <= a <= 0xD12D:
                    self.skip_insns.add(a)
                elif 0xD134 <= a <= 0xD1AE and a not in (0xD13F, 0xD164):
                    self.skip_insns.add(a)
                elif 0xD3D0 <= a <= 0xD436:
                    self.skip_insns.add(a)

    def _is_dead_selftest(self, a):
        if self.which == 'main':
            return a >= 0xF8F3 or (0x8048 <= a < 0x8059)
        return (0x5CFD <= a < 0x5D33) or a >= 0xF937 or (0x4002 <= a < 0x4017)

    def _build_paged_rom(self):
        """Pack only 64-byte ROM pages containing non-code data, eliminating dead 6809 opcodes."""
        lo = 0x8000 if self.which == 'main' else 0x4000
        hi = 0xF8F3 if self.which == 'main' else 0xF937
        code_b = set()
        for a, c in self.code.items():
            if lo <= a < hi:
                code_b.update(range(a, a + c[0]))
        data_b = set(range(lo, hi)) - code_b
        # Also include any static ROM dref targets in active gameplay code
        for a, (n, text, flow, tg, dref) in self.code.items():
            if self._is_dead_selftest(a): continue
            if dref is not None and lo <= dref < hi and not text.startswith(('JMP', 'JSR')):
                data_b.add(dref)
                if dref + 1 < hi: data_b.add(dref + 1)
        self.rom_lo = lo
        self.page_ofs = []
        self.packed_pages = set()
        self.packed_rom = bytearray()
        for idx_p, p in enumerate(range(lo, 0x10000, 64)):
            if any(x in data_b for x in range(p, p + 64)):
                self.packed_pages.add(idx_p)
                self.page_ofs.append(len(self.packed_rom))
                for x in range(p, p + 64):
                    self.packed_rom.append(self.mem.b(x))
            else:
                self.page_ofs.append(0)
        assert len(self.packed_rom) < 32768, f'{self.which} packed ROM too big: {len(self.packed_rom)}'

    def _rom_packed_ofs(self, addr):
        idx = (addr - self.rom_lo) >> 6
        return self.page_ofs[idx] + (addr & 63)

    def _rom_contiguous(self, lo_addr, hi_addr):
        """True if every 64B page covering [lo_addr .. hi_addr] is packed contiguously in packed_rom."""
        if lo_addr < self.rom_lo or hi_addr >= 0x10000:
            return False
        p0 = (lo_addr - self.rom_lo) >> 6
        p1 = (hi_addr - self.rom_lo) >> 6
        base_ofs = self.page_ofs[p0]
        for p in range(p0, p1 + 1):
            # Must be a genuinely packed page and contiguous with p0
            if p not in self.packed_pages or self.page_ofs[p] != base_ofs + (p - p0) * 64:
                return False
        return True

    def _reg_const_rom(self, reg):
        if reg == 'X': return self.const_x.get(self.cur_addr)
        if reg == 'Y': return self.const_y.get(self.cur_addr)
        return None

    def lbl(self, addr):
        return f'{self.pfx}_{addr:04X}'

    def nxt_id(self):
        self.uid += 1
        return f'.l{self.uid}'

    def emit(self, line):
        self.out.append(line)

    def _prepare_jtabs(self):
        # Build 68000 jump tables for all ptrs tables in syms + autotrace tables
        # Group dual-tables in sub where T1 immediately precedes T2
        all_tabs = {}
        for tab, (site, ents) in self.tables.items():
            all_tabs[tab] = list(ents)
        for a, s in self.syms.items():
            if s.kind == 'ptrs' and self.mem.has(a) and s.count and a < 0xFFF0:
                ents = []
                for i in range(s.count):
                    w = self.mem.w(a + 2 * i)
                    ents.append(w if w >= 0x4000 else None)
                all_tabs[a] = ents
        # Map each indirect JMP/JSR site to its table base(s)
        self.site_tables = {}
        addrs = sorted(self.code)
        idx = {a: i for i, a in enumerate(addrs)}
        for a in addrs:
            n, text, flow, tg, dref = self.code[a]
            m = re.match(r'(JMP|JSR)\s+\[([ABD]),([XYU])\]', text)
            if m:
                reg = m.group(3)
                found = []
                for j in range(idx[a] - 1, max(idx[a] - 14, -1), -1):
                    ja = addrs[j]
                    _, t, jf, _, _ = self.code[ja]
                    if jf in ('stop', 'jump', 'ijump'): break
                    mm = re.match(r'LD%s\s+#\$([0-9A-F]{4})' % reg, t)
                    if mm:
                        tb = int(mm.group(1), 16)
                        if tb in all_tabs:
                            found.append(tb)
                found = sorted(set(found))
                assert found, f'{self.which} {a:04X}: no jump table found for {text}'
                # If multiple tables (dual-table pattern), verify they are contiguous
                if len(found) == 2:
                    t1, t2 = found
                    assert t1 + 2 * len(all_tabs[t1]) == t2, f'non-contiguous dual table {t1:04X}, {t2:04X}'
                    comb = all_tabs[t1] + all_tabs[t2]
                    self.jtabs[t1] = comb
                    self.site_tables[a] = ('dual', t1, reg, m.group(2))
                else:
                    t1 = found[0]
                    if t1 not in self.jtabs:
                        self.jtabs[t1] = all_tabs[t1]
                    self.site_tables[a] = ('single', t1, reg, m.group(2))
            elif text == 'JSR   [1,U]':
                # Known 4 sites in main: B5C8 (B64B, 1,Y), B5E9 (B6FB, 2,Y), B617 (B6A3, 1,Y), E591 (E5DD, 1,Y)
                known = {
                    0xB5C8: (0xB64B, 1),
                    0xB5E9: (0xB6FB, 2),
                    0xB617: (0xB6A3, 1),
                    0xE591: (0xE5DD, 1),
                }
                assert a in known, f'unexpected JSR [1,U] at {a:04X}'
                t1, yoff = known[a]
                if t1 not in self.jtabs:
                    self.jtabs[t1] = all_tabs[t1]
                self.site_tables[a] = ('u1_y', t1, yoff, None)

    def _reg_is_ram(self, reg):
        if reg == 'U': return self.which == 'sub' or self.cur_addr < 0xF8F3
        if reg == 'X': return self.cur_addr in self.ram_x
        if reg == 'Y': return self.cur_addr in self.ram_y
        return False

    def _reg_is_rom(self, reg):
        if reg == 'X': return self.cur_addr in self.rom_x
        if reg == 'Y': return self.cur_addr in self.rom_y
        return False

    def _keep_x(self):
        return 'X' in self.live_in[self.cur_addr]

    def _ea_to_a0(self, kind, val, is_write=False, is_word=False):
        """Compute effective address into a0, OR return a direct 68000 EA string.
        Never touches d0, d1, d3, d4, d5, a3, a4, a5, a6, or live X flag.
        """
        keep_x = self._keep_x()
        if kind == 'dir':
            return f'${val:02X}(a4)'
        if kind == 'ext':
            if val < 0x3C00:
                if is_write and self.which == 'main' and 0x2000 <= val < 0x2800 and not self._hud_dirty_marked:
                    self.emit('\tst\t_oscar_hud_dirty')
                    self._hud_dirty_marked = True
                return f'${val:04X}(a4)'
            if val >= self.rom_lo:
                pofs = self._rom_packed_ofs(val)
                return f'${pofs:04X}(a5)'
            if val >= 0x4000:
                return f'${val:04X}(a6)'
            return None

        # Fast direct 68000 (d8,An,Dn.w) for RAM writes and proven-RAM X/Y/U accesses!
        if kind == 'idx_off':
            reg, off, ind = val
            if reg == 'S' and not ind:
                return f'{off}(a3)' if off else '(a3)'
            # Known constant ROM pointer + constant offset -> direct packed ROM access!
            if not ind and not is_write and reg in ('X', 'Y'):
                cbase = self._reg_const_rom(reg)
                if cbase is not None:
                    taddr = (cbase + off) & 0xFFFF
                    if self._rom_contiguous(taddr, taddr + (1 if is_word else 0)):
                        pofs = self._rom_packed_ofs(taddr)
                        return f'${pofs:04X}(a5)'
            max_off = 126 if is_word else 127
            is_ram = is_write or self._reg_is_ram(reg)
            if not ind and reg != 'S' and -128 <= off <= max_off and is_ram:
                r = REG16_MAP[reg]
                return f'{off}(a4,{r}.w)' if off else f'(a4,{r}.w)'
            if reg == 'S':
                self.emit(f'\tmove.b\t{off}(a3),d2')
                self.emit('\trol.w\t#8,d2')
                self.emit(f'\tmove.b\t{off+1}(a3),d2')
            else:
                r = REG16_MAP[reg]
                if off:
                    if not keep_x:
                        self.emit(f'\tmove.w\t{r},d2')
                        if -8 <= off <= 8:
                            self.emit(f'\t{"addq" if off > 0 else "subq"}.w\t#{abs(off)},d2')
                        else:
                            self.emit(f'\tadd.w\t#{off},d2')
                    else:
                        self.emit(f'\tmovea.w\t{r},a0')
                        if -8 <= off <= 8:
                            self.emit(f'\t{"addq" if off > 0 else "subq"}.w\t#{abs(off)},a0')
                        else:
                            self.emit(f'\tadda.w\t#{off},a0')
                        self.emit('\tmove.w\ta0,d2')
                else:
                    self.emit(f'\tmove.w\t{r},d2')
                if ind:
                    self._resolve_d2_to_a0(is_write=is_ram)
                    self.emit('\tmove.b\t(a0),d2')
                    self.emit('\trol.w\t#8,d2')
                    self.emit('\tmove.b\t1(a0),d2')
                    self._resolve_d2_to_a0(is_write=is_write)
                    return None
            self._resolve_d2_to_a0(is_write=is_ram, is_rom=(not is_ram and not ind and reg != 'S' and self._reg_is_rom(reg)))
            return None

        if kind == 'idx_post':
            reg, step, ind = val
            if reg == 'S' and not ind:
                self.emit('\tmove.l\ta3,a0')
                self.emit(f'\taddq.l\t#{step},a3')
                return None
            r = REG16_MAP[reg]
            is_ram = is_write or (self._reg_is_ram(reg) and not ind)
            is_rom = (not is_ram and not ind and self._reg_is_rom(reg))
            self.emit(f'\tmove.w\t{r},d2')
            if not keep_x:
                self.emit(f'\taddq.w\t#{step},{r}')
            else:
                self.emit(f'\tmovea.w\t{r},a0')
                self.emit(f'\taddq.w\t#{step},a0')
                self.emit(f'\tmove.w\ta0,{r}')
            if ind:
                self._resolve_d2_to_a0(is_write=self._reg_is_ram(reg), is_rom=self._reg_is_rom(reg))
                self.emit('\tmove.b\t(a0),d2')
                self.emit('\trol.w\t#8,d2')
                self.emit('\tmove.b\t1(a0),d2')
            if is_ram and not is_word and not ind:
                return '(a4,d2.w)'
            self._resolve_d2_to_a0(is_write=is_ram, is_rom=is_rom)
            return None

        if kind == 'idx_pre':
            reg, step, ind = val
            if reg == 'S' and not ind:
                self.emit(f'\tsubq.l\t#{step},a3')
                return '(a3)'
            r = REG16_MAP[reg]
            is_ram = is_write or (self._reg_is_ram(reg) and not ind)
            is_rom = (not is_ram and not ind and self._reg_is_rom(reg))
            if not keep_x:
                self.emit(f'\tsubq.w\t#{step},{r}')
                if is_ram and not ind:
                    return f'(a4,{r}.w)'
                self.emit(f'\tmove.w\t{r},d2')
            else:
                self.emit(f'\tmovea.w\t{r},a0')
                self.emit(f'\tsubq.w\t#{step},a0')
                self.emit(f'\tmove.w\ta0,{r}')
                if is_ram and not ind:
                    return f'(a4,{r}.w)'
                self.emit('\tmove.w\ta0,d2')
            if ind:
                self._resolve_d2_to_a0(is_write=self._reg_is_ram(reg), is_rom=self._reg_is_rom(reg))
                self.emit('\tmove.b\t(a0),d2')
                self.emit('\trol.w\t#8,d2')
                self.emit('\tmove.b\t1(a0),d2')
            self._resolve_d2_to_a0(is_write=is_ram, is_rom=is_rom)
            return None

        if kind == 'idx_reg':
            reg, acc, ind = val
            if acc == 'A':
                self.emit('\tmove.b\td0,d2')
                self.emit('\text.w\td2')
            elif acc == 'B':
                self.emit('\tmove.b\td1,d2')
                self.emit('\text.w\td2')
            elif acc == 'D':
                self.emit('\tmove.b\td0,d2')
                self.emit('\trol.w\t#8,d2')
                self.emit('\tmove.b\td1,d2')
            if reg == 'S':
                self.emit('\tlea\t(a3,d2.w),a0')
                if ind:
                    self.emit('\tmove.b\t(a0),d2')
                    self.emit('\trol.w\t#8,d2')
                    self.emit('\tmove.b\t1(a0),d2')
                    self._resolve_d2_to_a0(is_write=is_write)
                return None
            r = REG16_MAP[reg]
            # Fast path: known constant ROM table + A/B index when reachable range is contiguous in packed ROM!
            if not ind and not is_write and reg in ('X', 'Y') and acc in ('A', 'B'):
                cbase = self._reg_const_rom(reg)
                if cbase is not None:
                    # Simulate forward interval [lo, hi] across up to 4 contiguous preceding instructions
                    # (handles AND + LSR + ASL/LSL chains like ANDA #$03; ASLA -> [0, 6]!).
                    lo_off, hi_off = -128, 127
                    idx_a = self._addr_idx.get(self.cur_addr, -1)
                    if idx_a > 0:
                        win = []
                        cur_chk = self.cur_addr
                        for back in range(1, min(5, idx_a + 1)):
                            pa = self._sorted_addrs[idx_a - back]
                            pn, pt, pf, _, _ = self.code[pa]
                            if pf != 'next' or pa + pn != cur_chk or cur_chk in self.branch_targets:
                                break
                            win.append(pt)
                            cur_chk = pa
                        win.reverse()
                        lo_b, hi_b = None, None
                        for pt in win:
                            pmn = pt.split()[0]
                            parg = pt.split(None, 1)[1] if ' ' in pt else ''
                            if pmn == f'AND{acc}' and parg.startswith('#$'):
                                msk = int(parg[2:], 16)
                                lo_b, hi_b = 0, (msk if lo_b is None else min(hi_b, msk))
                            elif pmn == f'LSR{acc}':
                                if lo_b is None:
                                    lo_b, hi_b = 0, 127
                                else:
                                    lo_b, hi_b = lo_b >> 1, hi_b >> 1
                            elif pmn in (f'ASL{acc}', f'LSL{acc}'):
                                if lo_b is not None and (hi_b << 1) < 128:
                                    lo_b, hi_b = lo_b << 1, hi_b << 1
                                else:
                                    lo_b, hi_b = None, None
                            elif pmn in (f'LD{acc}', f'ADD{acc}', f'SUB{acc}', f'OR{acc}', f'EOR{acc}',
                                         f'INC{acc}', f'DEC{acc}', f'NEG{acc}', f'COM{acc}', f'CLR{acc}',
                                         'LDD', 'ADDD', 'SUBD', 'TFR', 'EXG', 'MUL', 'ABX', 'SEX'):
                                if pmn == f'CLR{acc}':
                                    lo_b, hi_b = 0, 0
                                else:
                                    lo_b, hi_b = None, None
                        if lo_b is not None and hi_b < 128:
                            lo_off, hi_off = lo_b, hi_b
                    if self._rom_contiguous(cbase + lo_off, cbase + hi_off + (1 if is_word else 0)):
                        pofs = self._rom_packed_ofs(cbase)
                        self.emit(f'\tlea\t${pofs:04X}(a5),a0')
                        self.emit('\tlea\t(a0,d2.w),a0')
                        return None
            is_ram = is_write or (self._reg_is_ram(reg) and not ind)
            is_rom = (not is_ram and not ind and self._reg_is_rom(reg))
            if not keep_x:
                self.emit(f'\tadd.w\t{r},d2')
            else:
                self.emit('\tmovea.w\td2,a0')
                self.emit(f'\tadda.w\t{r},a0')
                self.emit('\tmove.w\ta0,d2')
            if ind:
                self._resolve_d2_to_a0(is_write=self._reg_is_ram(reg), is_rom=self._reg_is_rom(reg))
                self.emit('\tmove.b\t(a0),d2')
                self.emit('\trol.w\t#8,d2')
                self.emit('\tmove.b\t1(a0),d2')
            if is_ram and not is_word and not ind:
                return '(a4,d2.w)'
            self._resolve_d2_to_a0(is_write=is_ram, is_rom=is_rom)
            return None

        raise RuntimeError(f'Unsupported EA {kind} {val}')

    def _resolve_d2_to_a0(self, is_write=False, is_rom=False):
        """Translate 16-bit virtual address in d2.w to 32-bit pointer in a0."""
        if is_write:
            self.emit('\tlea\t(a4,d2.w),a0')
            return
        if is_rom:
            self.emit('\tjsr\t_rd_rom_page')
            return
        self.emit(f'\tjsr\t_oscar_rd_a0_{self.pfx}')

    def _ea_for_lea(self, kind, val):
        """Compute 16-bit virtual address into d2.w (for LEAX/LEAY/LEAU) without clobbering X."""
        if kind == 'idx_off':
            reg, off, ind = val
            assert not ind
            if reg == 'S':
                self.emit('\tmove.l\ta3,a0')
                self.emit('\tsuba.l\ta4,a0')
            else:
                self.emit(f'\tmovea.w\t{REG16_MAP[reg]},a0')
            if off:
                if -8 <= off <= 8:
                    self.emit(f'\t{"addq" if off > 0 else "subq"}.w\t#{abs(off)},a0')
                else:
                    self.emit(f'\tadda.w\t#{off},a0')
            self.emit('\tmove.w\ta0,d2')
            return
        if kind == 'idx_reg':
            reg, acc, ind = val
            assert not ind
            if acc == 'A':
                self.emit('\tmove.b\td0,d2')
                self.emit('\text.w\td2')
            elif acc == 'B':
                self.emit('\tmove.b\td1,d2')
                self.emit('\text.w\td2')
            else:
                self.emit('\tmove.b\td0,d2')
                self.emit('\trol.w\t#8,d2')
                self.emit('\tmove.b\td1,d2')
            self.emit('\tmovea.w\td2,a0')
            self.emit(f'\tadda.w\t{REG16_MAP[reg]},a0')
            self.emit('\tmove.w\ta0,d2')
            return
        if kind == 'idx_post':
            reg, step, ind = val
            assert not ind
            r = REG16_MAP[reg]
            self.emit(f'\tmove.w\t{r},d2')
            self.emit(f'\tmovea.w\t{r},a0')
            self.emit(f'\taddq.w\t#{step},a0')
            self.emit(f'\tmove.w\ta0,{r}')
            return
        if kind == 'idx_pre':
            reg, step, ind = val
            assert not ind
            r = REG16_MAP[reg]
            self.emit(f'\tmovea.w\t{r},a0')
            self.emit(f'\tsubq.w\t#{step},a0')
            self.emit(f'\tmove.w\ta0,{r}')
            self.emit('\tmove.w\ta0,d2')
            return
        raise RuntimeError(f'Unsupported LEA EA {kind} {val}')

    def _is_even_static_ea(self, kind, val, ea):
        """True if ea is a guaranteed even-aligned 68000 address (dir/ext with even virtual addr)."""
        return ea is not None and kind in ('dir', 'ext') and (val & 1) == 0

    def _read16_to(self, kind, val, dst_reg):
        """Read 16-bit big-endian value from EA into dst_reg.w (alignment-safe, preserves X)."""
        if kind == 'imm':
            self.emit(f'\tmove.w\t#${val:04X},{dst_reg}')
            return
        ea = self._ea_to_a0(kind, val, is_write=False, is_word=True)
        if self._is_even_static_ea(kind, val, ea):
            self.emit(f'\tmove.w\t{ea},{dst_reg}')
        elif ea is not None:
            ea_hi, ea_lo = self._offset_ea_pair(ea)
            self.emit(f'\tmove.b\t{ea_hi},{dst_reg}')
            self.emit(f'\trol.w\t#8,{dst_reg}')
            self.emit(f'\tmove.b\t{ea_lo},{dst_reg}')
        else:
            self.emit(f'\tmove.b\t(a0),{dst_reg}')
            self.emit(f'\trol.w\t#8,{dst_reg}')
            self.emit(f'\tmove.b\t1(a0),{dst_reg}')

    def _offset_ea_pair(self, ea):
        """Given '$1234(a4)', '-$1234(a5)', '4(a3)', '(a3)', '4(a4,d3.w)', '(a4,d3.w)', return (hi, lo)."""
        if ea == '(a3)':
            return ('(a3)', '1(a3)')
        m = re.fullmatch(r'(-?\d*)\((a\d,d\d\.w)\)', ea)
        if m:
            off_s, inner = m.groups()
            v = int(off_s) if off_s else 0
            return (f'{v}({inner})' if v else f'({inner})', f'{v+1}({inner})')
        m = re.fullmatch(r'(-?)(\$[0-9A-Fa-f]+|\d+)\((a\d)\)', ea)
        assert m, f'unexpected ea {ea}'
        sign, num, reg = m.groups()
        v = int(num[1:], 16) if num.startswith('$') else int(num)
        if sign == '-': v = -v
        v2 = v + 1
        def fmt(x):
            if x == 0: return f'({reg})'
            if x < 0: return f'-${-x:04X}({reg})'
            return f'${x:04X}({reg})'
        return (fmt(v), fmt(v2))

    def _write16_from(self, kind, val, src_reg):
        """Write 16-bit value in src_reg.w to EA (alignment-safe, uses d6 scratch)."""
        ea = self._ea_to_a0(kind, val, is_write=True, is_word=True)
        if self._is_even_static_ea(kind, val, ea):
            self.emit(f'\tmove.w\t{src_reg},{ea}')
            return
        self.emit(f'\tmove.w\t{src_reg},d6')
        self.emit('\tror.w\t#8,d6')
        if ea is not None:
            ea_hi, ea_lo = self._offset_ea_pair(ea)
            self.emit(f'\tmove.b\td6,{ea_hi}')
            self.emit(f'\tmove.b\t{src_reg},{ea_lo}')
        else:
            self.emit('\tmove.b\td6,(a0)')
            self.emit(f'\tmove.b\t{src_reg},1(a0)')

    def _emit_hw_read8(self, addr, dst_reg):
        """Handle static 8-bit hardware read from $3C00-$3FFF."""
        if addr == 0x3C00:
            self.emit(f'\tmove.b\t_oscar_in0,{dst_reg}')
        elif addr == 0x3C01:
            self.emit(f'\tmove.b\t_oscar_in1,{dst_reg}')
        elif addr == 0x3C02:
            # Toggle vblank bit 7 on every poll so vblank-wait loops exit cleanly
            self.emit('\teor.b\t#$80,_oscar_vblank')
            self.emit(f'\tmove.b\t_oscar_in2,{dst_reg}')
            self.emit(f'\tor.b\t_oscar_vblank,{dst_reg}')
        elif addr == 0x3C03:
            self.emit(f'\tmove.b\t_oscar_dsw0,{dst_reg}')
        elif addr == 0x3C04:
            self.emit(f'\tmove.b\t_oscar_dsw1,{dst_reg}')
        else:
            self.emit(f'\tmove.b\t#$FF,{dst_reg}')

    def _emit_hw_write8(self, addr, src_reg):
        """Handle static 8-bit hardware write to $3C00-$3FFF."""
        if 0x3C00 <= addr < 0x3C08:
            # BAC06 control register
            self.emit(f'\tmove.b\t{src_reg},_oscar_ctrl+{(addr & 7) >> 1}')
        elif addr == 0x3C80:
            # SPRITE_DMA: latch sprite_ram ($3000-$37FF) into oscar_sprbuf
            self.emit('\tjsr\t_oscar_sprite_dma')
        elif addr == 0x3D00:
            # BANK switch (main CPU): update a6 to selected 16KB bank of ed09
            self.emit(f'\tmove.b\t{src_reg},d2')
            self.emit('\tjsr\t_oscar_set_bank')
        elif addr == 0x3D80:
            # SOUND_LATCH: record in _oscar_last_sound + 16-byte ring queue for Paula audio
            self.emit(f'\tmove.b\t{src_reg},d2')
            self.emit('\tjsr\t_oscar_push_sound')
        elif addr == 0x3E00:
            pass  # COIN_CLR
        elif addr == 0x3E80:
            # SUB_IRQ_ON: if sub_cmd < 0 (bit 7 set, e.g. $80 stage setup), run sub command now!
            lskip = self.nxt_id()
            self.emit('\ttst.b\t$11(a4)')
            self.emit(f'\tbpl.s\t{lskip}')
            self.emit('\tjsr\t_oscar_sub_command')
            self.emit(f'{lskip}:')
        elif addr == 0x3E81:
            pass  # MAIN_IRQ_OFF
        elif addr == 0x3E82:
            # MAIN_IRQ_ON (from sub): invoke main's irq_handler (plays sound or calls score_add!)
            self.emit('\tjsr\t_oscar_main_irq')
        elif addr == 0x3E83:
            pass  # SUB_IRQ_OFF
        else:
            pass

    def _emit_hw_write16_d(self, addr):
        """Handle static 16-bit STD write to $3C10 (scroll X) or $3C12 (scroll Y)."""
        if addr == 0x3C10:
            self.emit('\tmove.b\td0,_oscar_scroll_x')
            self.emit('\tmove.b\td1,_oscar_scroll_x+1')
        elif addr == 0x3C12:
            self.emit('\tmove.b\td0,_oscar_scroll_y')
            self.emit('\tmove.b\td1,_oscar_scroll_y+1')
        else:
            self._emit_hw_write8(addr, 'd0')
            self._emit_hw_write8(addr + 1, 'd1')

    def _save_cx(self):
        self.emit('\tmove.w\tsr,d7')

    def _restore_c(self, need_nzv):
        if not need_nzv:
            self.emit('\tmove.w\td7,ccr')
        else:
            self.emit('\tmove.w\tsr,d6')
            self.emit('\tandi.w\t#$11,d7')
            self.emit('\tandi.w\t#$0E,d6')
            self.emit('\tor.w\td7,d6')
            self.emit('\tmove.w\td6,ccr')

    def transcode_insn(self, a):
        self.cur_addr = a
        if a in self.branch_targets:
            self._hud_dirty_marked = False
        n, text, flow, tg, dref = self.code[a]
        if flow != 'next':
            # Next instruction starts a new control-flow region
            self._hud_dirty_reset_next = True
        elif getattr(self, '_hud_dirty_reset_next', False):
            self._hud_dirty_marked = False
            self._hud_dirty_reset_next = False
        parts = text.split(None, 1)
        mn = parts[0]
        arg = parts[1] if len(parts) > 1 else ''
        live_after = self.live_out[a]
        need_nzv = bool(live_after & {'N', 'Z', 'V'})
        need_c = 'C' in live_after
        need_x = 'X' in live_after
        need_cx = need_c or need_x
        need_h = 'H' in live_after

        # --- Special lockstep hooks in main/sub ---
        if self.which == 'main':
            # In frame ($897F):
            #   L89AC: wait for sub_ack >= 1 -> invoke sub_phase1() + sub_phase2() synchronously!
            #   (On real hardware sub finishes shots_hit_enemies right after sub_ack=1, before main draws enemies/shots.)
            if a == 0x89AC:
                self.emit('\tjsr\t_oscar_sub_both')
            # Skip full sprites_build on Tick 1 of a 25fps pair (keep only dying score/sound & enemy_0E side effects!)
            if a == 0xAC70:
                self.emit('\ttst.b\t_oscar_skip_sprdma')
                self.emit('\tbeq.s\t.m_AC70_noskip')
                self.emit('\tjmp\tm_sprites_tick1')
                self.emit('.m_AC70_noskip:')
            # Mark HUD text palette dirty whenever palette_load ($E97C) or the 4-frame HUD shimmer ($EE3B) runs
            if a in (0xE97C, 0xEE3B):
                self.emit('\tst\t_oscar_pal_dirty')
            # Mark HUD text_ram dirty whenever any text helper runs or a register loads $2000-$27FF
            if not self._hud_dirty_marked and (a in (0xEDD3, 0xEDE0, 0xEF50, 0xF30A) or (
                mn in ('LDX', 'LDY', 'LDU') and arg.startswith('#$2') and len(arg) == 6
                and 0x2000 <= int(arg[2:], 16) < 0x2800
            )):
                self.emit('\tst\t_oscar_hud_dirty')
                self._hud_dirty_marked = True
            # Skip idle_count spin wait in vblank_wait ($EE1A-$EE26 and $EEF0-$EEF5)
            # Note: $3C02 toggle already exits them in 1-2 loops! Leaving intact is even simpler,
            # and for lockstep verification we can sync idle_count cleanly via hook at EE28.
            if a == 0xEE28:
                self.emit('\tjsr\t_oscar_vblank_hook')
            # Skip JSR $1800 (RAM self-test/title code copied by sub)
            if mn == 'JSR' and arg == '$1800':
                self.emit('\t; skipped JSR $1800 (RAM code)')
                return
        if self.which == 'sub':
            # Skip sub's boot idle loop / irq_frame wait; we call phase1/phase2/command directly
            pass

        # ---- Peephole skips & fast-paths ----
        if a in self.skip_insns:
            return
        if self.which == 'main' and a == 0x9051:
            # Bit-exact fast-path for main player_lift_check ($9051..$90C8): 3..11 lifts at $04D4, stride 19 (odd-safe!)
            self.emit('\tmoveq\t#0,d2')
            self.emit('\tmove.b\t$7F(a4),d2')
            self.emit('\tsubq.b\t#4,d2')
            self.emit('\tbcs.w\tm_90C9')
            self.emit('\tmoveq\t#0,d7')
            self.emit('\tlea\t.pl_cnt(pc),a0')
            self.emit('\tmove.b\t(a0,d2.w),d7')
            self.emit('\tsubq.w\t#1,d7')
            self.emit('\tmove.b\t$21(a4),d6')
            self.emit('\tlsl.w\t#8,d6')
            self.emit('\tmove.b\t$22(a4),d6')     # d6.w = player_x
            self.emit('\tmove.b\t3(a4,d5.w),d4')
            self.emit('\tlsl.w\t#8,d4')
            self.emit('\tmove.b\t4(a4,d5.w),d4')
            self.emit('\taddi.w\t#$0010,d4')      # d4.w = (3,U) + $10
            self.emit('\tmove.w\t#$04D4,d3')
            self.emit('.pl_lp:')
            self.emit('\tlea\t(a4,d3.w),a0')
            self.emit('\tmove.b\t(a0),d0')
            self.emit('\tandi.b\t#$C0,d0')
            self.emit('\tcmpi.b\t#$C0,d0')
            self.emit('\tbne.s\t.pl_nx')
            self.emit('\ttst.b\t7(a0)')
            self.emit('\tbne.s\t.pl_nx')
            self.emit('\tmove.b\t8(a0),d0')
            self.emit('\taddi.b\t#$14,d0')
            self.emit('\tcmp.b\t$57(a4),d0')
            self.emit('\tblo.s\t.pl_nx')
            self.emit('\tmove.w\td6,d0')
            self.emit('\tmove.b\t4(a0),d1')
            self.emit('\tlsl.w\t#8,d1')
            self.emit('\tmove.b\t5(a0),d1')
            self.emit('\tsub.w\td1,d0')
            self.emit('\tbcc.s\t.pl_px')
            self.emit('\tneg.w\td0')
            self.emit('.pl_px:')
            self.emit('\tcmpi.w\t#$0011,d0')
            self.emit('\tbhi.s\t.pl_nx')
            self.emit('\tmove.w\td4,d0')
            self.emit('\tmove.b\t1(a0),d1')
            self.emit('\tlsl.w\t#8,d1')
            self.emit('\tmove.b\t2(a0),d1')
            self.emit('\tsub.w\td1,d0')
            self.emit('\tbcc.s\t.pl_nx')
            self.emit('\tneg.w\td0')
            self.emit('\tcmpi.w\t#$000B,d0')
            self.emit('\tbhi.s\t.pl_nx')
            self.emit('\tcmpi.w\t#$0007,d0')
            self.emit('\tbls.s\t.pl_nx')
            # Landed on lift!
            self.emit('\taddq.b\t#1,d7')
            self.emit('\tmove.b\td7,6(a4,d5.w)')
            self.emit('\tori.b\t#$40,$7C(a4)')
            self.emit('\tclr.b\t$33(a4)')
            self.emit('\tclr.b\t$3C(a4)')
            self.emit('\tclr.b\t$45(a4)')
            self.emit('\tsubi.w\t#$0018,d1')
            self.emit('\tmove.w\td1,$1E(a4)')
            self.emit('\tmove.b\t3(a0),$20(a4)')
            self.emit('\tmove.w\td3,$6E(a4)')
            self.emit('\tmoveq\t#6,d1')
            self.emit('\tjsr\tm_F704')
            self.emit('\tbra.w\tm_9147')
            self.emit('.pl_nx:')
            self.emit('\taddi.w\t#19,d3')
            self.emit('\tdbra\td7,.pl_lp')
            self.emit('\tclr.b\t6(a4,d5.w)')
            self.emit('\tbra.w\tm_90C9')
            self.emit('.pl_cnt:\tdc.b\t3,4,11,10')
            self.emit('\tcnop\t0,2')
            return
        if self.which == 'main' and a == 0x926F:
            # Bit-exact fast-path for map_cell_at ($926F..$92A8):
            #   ram[$5F] &= 1; ram[$5D] &= 1;
            #   Y = $2800 | (ram[$5F]<<10) | (ram[$5D]<<9) | ((ram[$5E]&$F0)<<1) | ((ram[$60]>>4)<<1)
            #   A = (ram[Y] & $0F) >= 6 ? $FF : 0; B = ram[Y+1]; X preserved; N/Z/V set from A
            self.emit('\tmoveq\t#1,d2')
            self.emit('\tand.b\td2,$5F(a4)')
            self.emit('\tand.b\td2,$5D(a4)')
            self.emit('\tmove.w\t#$2800,d4')
            self.emit('\ttst.b\t$5F(a4)')
            self.emit('\tbeq.s\t.mc_n5f')
            self.emit('\tori.w\t#$0400,d4')
            self.emit('.mc_n5f:')
            self.emit('\ttst.b\t$5D(a4)')
            self.emit('\tbeq.s\t.mc_n5d')
            self.emit('\tori.w\t#$0200,d4')
            self.emit('.mc_n5d:')
            self.emit('\tmoveq\t#0,d2')
            self.emit('\tmove.b\t$5E(a4),d2')
            self.emit('\tandi.b\t#$F0,d2')
            self.emit('\tadd.w\td2,d2')
            self.emit('\tor.w\td2,d4')
            self.emit('\tmoveq\t#0,d2')
            self.emit('\tmove.b\t$60(a4),d2')
            self.emit('\tlsr.b\t#4,d2')
            self.emit('\tadd.w\td2,d2')
            self.emit('\tor.w\td2,d4')
            self.emit('\tmove.b\t(a4,d4.w),d0')
            self.emit('\tmove.b\t1(a4,d4.w),d1')
            self.emit('\tandi.b\t#$0F,d0')
            self.emit('\tcmpi.b\t#$06,d0')
            self.emit('\tbcc.s\t.mc_solid')
            self.emit('\tmoveq\t#0,d0')
            self.emit('\trts')
            self.emit('.mc_solid:')
            self.emit('\tmoveq\t#-1,d0')
            self.emit('\trts')
            return
        if self.which == 'main' and a == 0x9901:
            # Bit-exact fast-path for main shots_update ($9901..$993C): 8 slots at $00EA, stride 24
            self.emit('\tsubq.w\t#3,d5')
            self.emit('\tmove.w\t#$00EA,d3')
            self.emit('.su_lp:')
            self.emit('\tmove.b\t(a4,d3.w),d0')
            self.emit('\tbpl.s\t.su_nx')
            self.emit('\tbtst\t#6,d0')
            self.emit('\tbeq.s\t.su_go')
            self.emit('\taddq.b\t#1,21(a4,d3.w)')
            self.emit('\tmove.b\t21(a4,d3.w),d0')
            self.emit('\tcmpi.b\t#1,1(a4,d3.w)')
            self.emit('\tbhi.s\t.su_d2')
            self.emit('\tcmpi.b\t#2,d0')
            self.emit('\tbcs.s\t.su_go')
            self.emit('\tclr.b\t(a4,d3.w)')
            self.emit('\tbra.s\t.su_nx')
            self.emit('.su_d2:')
            self.emit('\tcmpi.b\t#16,d0')
            self.emit('\tbcs.s\t.su_go')
            self.emit('\tclr.b\t(a4,d3.w)')
            self.emit('\tbra.s\t.su_nx')
            self.emit('.su_go:')
            self.emit('\tmoveq\t#0,d2')
            self.emit('\tmove.b\t1(a4,d3.w),d2')
            self.emit('\tlsl.w\t#2,d2')
            self.emit('\tlea\tm_jtab_993D,a0')
            self.emit('\tmove.l\t(a0,d2.w),a0')
            self.emit('\tjsr\t(a0)')
            self.emit('.su_nx:')
            self.emit('\taddi.w\t#24,d3')
            self.emit('\tcmpi.w\t#$01AA,d3')
            self.emit('\tbne.s\t.su_lp')
            self.emit('\taddq.w\t#3,d5')
            self.emit('\trts')
            return
        if self.which == 'main' and a in (0x9950, 0x9996, 0x99C1):
            # Bit-exact fast-path for standard player shot updaters ($9950, $9996, $99C1)
            self.emit('\tlea\t(a4,d3.w),a0')
            self.emit('\tbtst\t#6,(a0)')
            self.emit('\tbne.s\t.st_rc')
            self.emit('\taddq.b\t#1,22(a0)')
            self.emit('\tmoveq\t#0,d1')
            self.emit('\tmove.b\t$96(a4),d1')
            self.emit('\tandi.b\t#3,d1')
            self.emit('\tmove.b\t22(a0),d0')
            self.emit('\tcmp.b\t.st_dur(pc,d1.w),d0')
            self.emit('\tbcs.s\t.st_mv')
            self.emit('\tori.b\t#$40,(a0)')
            self.emit('\tclr.b\t22(a0)')
            self.emit('\trts')
            self.emit('.st_mv:')
            self.emit('\tbsr\tm_997B')
            self.emit('.st_rc:')
            self.emit('\tbsr\tm_99EC')
            self.emit('\tbra\tm_9F8F')
            self.emit('\tcnop\t0,2')
            self.emit('.st_dur:\tdc.b\t$0B,$0E,$11,$A6')
            return
        if self.which == 'main' and a == 0x997B:
            # Bit-exact fast-path for shot 24-bit fixed-point velocity step ($997B..$9995)
            # X = d3.w (even, $00EA + k*24): [2,3,4] += signext16([12,13]), [5,6,7] += signext16([14,15])
            self.emit('\tlea\t(a4,d3.w),a0')
            self.emit('\tmove.b\t12(a0),d0')
            self.emit('\tmove.b\t13(a0),d1')
            self.emit('\tmove.b\t3(a0),d6')
            self.emit('\tadd.b\t4(a0),d1')
            self.emit('\taddx.b\td6,d0')
            self.emit('\tmove.b\td0,3(a0)')
            self.emit('\tmove.b\td1,4(a0)')
            self.emit('\tmove.b\t12(a0),d2')
            self.emit('\tsmi\td0')
            self.emit('\tmove.b\t2(a0),d6')
            self.emit('\taddx.b\td6,d0')
            self.emit('\tmove.b\td0,2(a0)')
            self.emit('\tmove.b\t14(a0),d0')
            self.emit('\tmove.b\t15(a0),d1')
            self.emit('\tmove.b\t6(a0),d6')
            self.emit('\tadd.b\t7(a0),d1')
            self.emit('\taddx.b\td6,d0')
            self.emit('\tmove.b\td0,6(a0)')
            self.emit('\tmove.b\td1,7(a0)')
            self.emit('\tmove.b\t14(a0),d2')
            self.emit('\tsmi\td0')
            self.emit('\tmove.b\t5(a0),d6')
            self.emit('\taddx.b\td6,d0')
            self.emit('\tmove.b\td0,5(a0)')
            self.emit('\trts')
            return
        if self.which == 'main' and a == 0x99EC:
            # Bit-exact fast-path for shot world->screen relative coords ($99EC..$99FA)
            self.emit('\tlea\t(a4,d3.w),a0')
            self.emit('\tmove.w\t$84(a4),d0')
            self.emit('\taddi.w\t#$0100,d0')
            self.emit('\tsub.w\t2(a0),d0')
            self.emit('\tmove.w\td0,8(a0)')
            self.emit('\tmove.b\t$87(a4),d0')
            self.emit('\taddq.b\t#1,d0')
            self.emit('\tlsl.w\t#8,d0')
            self.emit('\tmove.b\t$88(a4),d0')
            self.emit('\tmove.b\t5(a0),d1')
            self.emit('\tlsl.w\t#8,d1')
            self.emit('\tmove.b\t6(a0),d1')
            self.emit('\tsub.w\td1,d0')
            self.emit('\tmove.w\td0,10(a0)')
            self.emit('\trts')
            return
        if self.which == 'main' and a == 0x9F8F:
            # Bit-exact fast-path for shot screen bounds + terrain collision ($9F8F..$9FE0)
            self.emit('\tlea\t(a4,d3.w),a0')
            self.emit('\tmove.w\t10(a0),d0')
            self.emit('\tsubi.w\t#$0080,d0')
            self.emit('\tbcc.s\t.sb_x')
            self.emit('\tneg.w\td0')
            self.emit('.sb_x:')
            self.emit('\tcmpi.w\t#$0090,d0')
            self.emit('\tbcc.s\t.sb_cl')
            self.emit('\tmove.w\t8(a0),d0')
            self.emit('\tsubi.w\t#$0080,d0')
            self.emit('\tbcc.s\t.sb_y')
            self.emit('\tneg.w\td0')
            self.emit('.sb_y:')
            self.emit('\tcmpi.w\t#$0090,d0')
            self.emit('\tbcc.s\t.sb_cl')
            self.emit('\tbtst\t#6,(a0)')
            self.emit('\tbne.s\t.sb_ok')
            self.emit('\tmove.b\t1(a0),d0')
            self.emit('\tcmpi.b\t#3,d0')
            self.emit('\tbeq.s\t.sb_ok')
            self.emit('\tcmpi.b\t#7,d0')
            self.emit('\tbeq.s\t.sb_ok')
            self.emit('\tmove.b\t5(a0),$5F(a4)')
            self.emit('\tmove.b\t6(a0),$60(a4)')
            self.emit('\tmove.b\t2(a0),$5D(a4)')
            self.emit('\tmove.b\t3(a0),$5E(a4)')
            self.emit('\tbsr\tm_926F')
            self.emit('\ttst.b\td0')
            self.emit('\tbpl.s\t.sb_ok')
            self.emit('\tori.b\t#$40,(a4,d3.w)')
            self.emit('\tmoveq\t#$15,d1')
            self.emit('\tjmp\tm_F704')
            self.emit('.sb_cl:')
            self.emit('\tclr.b\t(a0)')
            self.emit('.sb_ok:')
            self.emit('\trts')
            return
        if self.which == 'main' and a == 0xA154:
            # Bit-exact fast-path for main helpers_update ($A154..$A1C7): 3 slots at $009F, stride 25
            self.emit('\tsubq.w\t#4,d5')
            self.emit('\tmove.b\t$1F(a4),d0')
            self.emit('\tlsl.w\t#8,d0')
            self.emit('\tmove.b\t$20(a4),d0')
            self.emit('\tsub.w\t$34(a4),d0')
            self.emit('\tmove.b\td0,1(a4,d5.w)')
            self.emit('\tlsr.w\t#8,d0')
            self.emit('\tmove.b\td0,(a4,d5.w)')
            self.emit('\tmove.w\t$22(a4),d0')
            self.emit('\tsub.w\t$36(a4),d0')
            self.emit('\tmove.b\td0,3(a4,d5.w)')
            self.emit('\tlsr.w\t#8,d0')
            self.emit('\tmove.b\td0,2(a4,d5.w)')
            self.emit('\tmove.w\t#$009F,d3')
            self.emit('.hu_lp:')
            self.emit('\tmove.b\t(a4,d3.w),d0')
            self.emit('\tbpl.s\t.hu_nx')
            self.emit('\tbtst\t#6,d0')
            self.emit('\tbeq.s\t.hu_go')
            self.emit('\taddq.b\t#1,19(a4,d3.w)')
            self.emit('\tcmpi.b\t#$1C,19(a4,d3.w)')
            self.emit('\tbcs.s\t.hu_sf')
            self.emit('\tclr.b\t(a4,d3.w)')
            self.emit('\tsubq.b\t#1,$95(a4)')
            self.emit('\tjsr\tm_8650')
            self.emit('\tbra.s\t.hu_nx')
            self.emit('.hu_sf:')
            self.emit('\tmoveq\t#$11,d1')
            self.emit('\tjsr\tm_F704')
            self.emit('\tmove.b\t(a4,d3.w),d0')
            self.emit('.hu_go:')
            self.emit('\tmoveq\t#0,d2')
            self.emit('\tmove.b\td0,d2')
            self.emit('\tandi.b\t#6,d2')
            self.emit('\tadd.w\td2,d2')
            self.emit('\tlea\tm_jtab_A1C8,a0')
            self.emit('\tmove.l\t(a0,d2.w),a0')
            self.emit('\tjsr\t(a0)')
            self.emit('.hu_nx:')
            self.emit('\taddi.w\t#25,d3')
            self.emit('\tcmpi.w\t#$00EA,d3')
            self.emit('\tbne.s\t.hu_lp')
            self.emit('\tmove.b\t$1F(a4),$34(a4)')
            self.emit('\tmove.b\t$20(a4),$35(a4)')
            self.emit('\tmove.w\t$22(a4),$36(a4)')
            # Fill ram[$98..$9A] with active helper types (0 if inactive, else ((flags&6)>>1)+1)
            self.emit('\tlea\t$009F(a4),a0')
            self.emit('\tlea\t$0098(a4),a1')
            self.emit('\tmoveq\t#2,d7')
            self.emit('.hu_t:')
            self.emit('\tmove.b\t(a0),d0')
            self.emit('\tbpl.s\t.hu_t0')
            self.emit('\tandi.b\t#6,d0')
            self.emit('\tlsr.b\t#1,d0')
            self.emit('\taddq.b\t#1,d0')
            self.emit('\tbra.s\t.hu_ts')
            self.emit('.hu_t0:')
            self.emit('\tmoveq\t#0,d0')
            self.emit('.hu_ts:')
            self.emit('\tmove.b\td0,(a1)+')
            self.emit('\tlea\t25(a0),a0')
            self.emit('\tdbra\td7,.hu_t')
            self.emit('\taddq.w\t#4,d5')
            self.emit('\trts')
            return
        if self.which == 'main' and a in (0xA1D3, 0xA229, 0xA269):
            # Bit-exact fast-paths for PCU helper updaters ($A1D3, $A229, $A269 + $A2AE + $A2E3).
            # d3 = helper slot ($009F/$00B8/$00D1, stride 25 -> odd-safe!), d5 = U frame (dy at 0..1, dx at 2..3).
            # Must preserve d3 and d5!
            self.emit('\tlea\t(a4,d3.w),a0')
            self.emit('\taddq.b\t#1,20(a0)')
            if a == 0xA1D3:
                # Emit shared 24-bit helper step + world->screen helpers once at $A1D3
                self.emit('\tbsr.s\t.hp_step')
                self.emit('\tmove.b\t11(a0),d0')
                self.emit('\tlsl.w\t#8,d0')
                self.emit('\tmove.b\t12(a0),d0')
                self.emit('\tmove.b\t15(a0),d1')
                self.emit('\tlsl.w\t#8,d1')
                self.emit('\tmove.b\t16(a0),d1')
                self.emit('\tadd.w\td1,d0')
                self.emit('\tcmpi.w\t#$01C0,d0')
                self.emit('\tbgt.s\t.h1_hi')
                self.emit('\tcmpi.w\t#$FE40,d0')
                self.emit('\tblt.s\t.h1_lo')
                self.emit('\tbra.s\t.h1_st')
                self.emit('.h1_hi:')
                self.emit('\tmove.w\t#$01C0,d0')
                self.emit('\tbra.s\t.h1_fl')
                self.emit('.h1_lo:')
                self.emit('\tmove.w\t#$FE40,d0')
                self.emit('.h1_fl:')
                self.emit('\tneg.w\td1')
                self.emit('\tmove.b\td1,16(a0)')
                self.emit('\tlsr.w\t#8,d1')
                self.emit('\tmove.b\td1,15(a0)')
                self.emit('\tmove.b\t13(a0),d1')
                self.emit('\tlsl.w\t#8,d1')
                self.emit('\tmove.b\t14(a0),d1')
                self.emit('\tneg.w\td1')
                self.emit('\tmove.b\td1,14(a0)')
                self.emit('\tlsr.w\t#8,d1')
                self.emit('\tmove.b\td1,13(a0)')
                self.emit('\teori.b\t#1,(a0)')
                self.emit('.h1_st:')
                self.emit('\tmove.b\td0,12(a0)')
                self.emit('\tlsr.w\t#8,d0')
                self.emit('\tmove.b\td0,11(a0)')
                self.emit('\tbra.s\t.hp_rel')
                # Shared $A2AE: [1,2,3] += sx24(0,U) + sx24([11,12]); [4,5,6] += sx24(2,U) + sx24([13,14])
                self.emit('.hp_step:')
                self.emit('\tlea\t(a4,d5.w),a1')
                self.emit('\tmove.b\t1(a0),d0')
                self.emit('\tswap\td0')
                self.emit('\tmove.b\t2(a0),d0')
                self.emit('\tlsl.w\t#8,d0')
                self.emit('\tmove.b\t3(a0),d0')
                self.emit('\tmove.b\t(a1),d1')
                self.emit('\tlsl.w\t#8,d1')
                self.emit('\tmove.b\t1(a1),d1')
                self.emit('\text.l\td1')
                self.emit('\tadd.l\td1,d0')
                self.emit('\tmove.b\t11(a0),d1')
                self.emit('\tlsl.w\t#8,d1')
                self.emit('\tmove.b\t12(a0),d1')
                self.emit('\text.l\td1')
                self.emit('\tadd.l\td1,d0')
                self.emit('\tmove.b\td0,3(a0)')
                self.emit('\tlsr.w\t#8,d0')
                self.emit('\tmove.b\td0,2(a0)')
                self.emit('\tswap\td0')
                self.emit('\tmove.b\td0,1(a0)')
                self.emit('\tmove.b\t4(a0),d0')
                self.emit('\tswap\td0')
                self.emit('\tmove.b\t5(a0),d0')
                self.emit('\tlsl.w\t#8,d0')
                self.emit('\tmove.b\t6(a0),d0')
                self.emit('\tmove.b\t2(a1),d1')
                self.emit('\tlsl.w\t#8,d1')
                self.emit('\tmove.b\t3(a1),d1')
                self.emit('\text.l\td1')
                self.emit('\tadd.l\td1,d0')
                self.emit('\tmove.b\t13(a0),d1')
                self.emit('\tlsl.w\t#8,d1')
                self.emit('\tmove.b\t14(a0),d1')
                self.emit('\text.l\td1')
                self.emit('\tadd.l\td1,d0')
                self.emit('\tmove.b\td0,6(a0)')
                self.emit('\tlsr.w\t#8,d0')
                self.emit('\tmove.b\td0,5(a0)')
                self.emit('\tswap\td0')
                self.emit('\tmove.b\td0,4(a0)')
                self.emit('\trts')
                # Shared $A2E3: [7,8] = (ram[$84]+$0100) - [1,2]; [9,10] = (ram[$87]+$0100) - [4,5]
                self.emit('.hp_rel:')
                self.emit('\tmove.w\t$84(a4),d0')
                self.emit('\taddi.w\t#$0100,d0')
                self.emit('\tmove.b\t1(a0),d1')
                self.emit('\tlsl.w\t#8,d1')
                self.emit('\tmove.b\t2(a0),d1')
                self.emit('\tsub.w\td1,d0')
                self.emit('\tmove.b\td0,8(a0)')
                self.emit('\tlsr.w\t#8,d0')
                self.emit('\tmove.b\td0,7(a0)')
                self.emit('\tmove.b\t$87(a4),d0')
                self.emit('\taddq.b\t#1,d0')
                self.emit('\tlsl.w\t#8,d0')
                self.emit('\tmove.b\t$88(a4),d0')
                self.emit('\tmove.b\t4(a0),d1')
                self.emit('\tlsl.w\t#8,d1')
                self.emit('\tmove.b\t5(a0),d1')
                self.emit('\tsub.w\td1,d0')
                self.emit('\tmove.b\td0,10(a0)')
                self.emit('\tlsr.w\t#8,d0')
                self.emit('\tmove.b\td0,9(a0)')
                self.emit('\trts')
                # Global aliases for $A229 and $A269
                self.emit('m_hp_step\tequ\t.hp_step')
                self.emit('m_hp_rel\tequ\t.hp_rel')
            elif a == 0xA229:
                self.emit('\tbsr.w\tm_hp_step')
                self.emit('\tmove.b\t11(a0),d0')
                self.emit('\tlsl.w\t#8,d0')
                self.emit('\tmove.b\t12(a0),d0')
                self.emit('\tmove.b\t15(a0),d1')
                self.emit('\tlsl.w\t#8,d1')
                self.emit('\tmove.b\t16(a0),d1')
                self.emit('\tadd.w\td1,d0')
                self.emit('\tcmpi.w\t#$0180,d0')
                self.emit('\tbgt.s\t.h2_hi')
                self.emit('\tcmpi.w\t#$FE80,d0')
                self.emit('\tblt.s\t.h2_lo')
                self.emit('\tbra.s\t.h2_st')
                self.emit('.h2_hi:')
                self.emit('\tmove.w\t#$0180,d0')
                self.emit('\tbra.s\t.h2_fl')
                self.emit('.h2_lo:')
                self.emit('\tmove.w\t#$FE80,d0')
                self.emit('.h2_fl:')
                self.emit('\tneg.w\td1')
                self.emit('\tmove.b\td1,16(a0)')
                self.emit('\tlsr.w\t#8,d1')
                self.emit('\tmove.b\td1,15(a0)')
                self.emit('.h2_st:')
                self.emit('\tmove.b\td0,12(a0)')
                self.emit('\tmove.w\td0,d1')
                self.emit('\tlsr.w\t#8,d1')
                self.emit('\tmove.b\td1,11(a0)')
                self.emit('\ttst.w\td0')
                self.emit('\tbne.s\t.h2_go')
                self.emit('\teori.b\t#1,(a0)')
                self.emit('.h2_go:')
                self.emit('\tbra.w\tm_hp_rel')
            else:  # 0xA269
                self.emit('\tbsr.w\tm_hp_step')
                self.emit('\tmove.b\t13(a0),d0')
                self.emit('\tlsl.w\t#8,d0')
                self.emit('\tmove.b\t14(a0),d0')
                self.emit('\tmove.b\t17(a0),d1')
                self.emit('\tlsl.w\t#8,d1')
                self.emit('\tmove.b\t18(a0),d1')
                self.emit('\tadd.w\td1,d0')
                self.emit('\tcmpi.w\t#$0200,d0')
                self.emit('\tbgt.s\t.h3_hi')
                self.emit('\tcmpi.w\t#$FE00,d0')
                self.emit('\tblt.s\t.h3_lo')
                self.emit('\tbra.s\t.h3_st')
                self.emit('.h3_hi:')
                self.emit('\tmove.w\t#$0200,d0')
                self.emit('\tbra.s\t.h3_fl')
                self.emit('.h3_lo:')
                self.emit('\tmove.w\t#$FE00,d0')
                self.emit('.h3_fl:')
                self.emit('\tneg.w\td1')
                self.emit('\tmove.b\td1,18(a0)')
                self.emit('\tlsr.w\t#8,d1')
                self.emit('\tmove.b\td1,17(a0)')
                self.emit('.h3_st:')
                self.emit('\tmove.b\td0,14(a0)')
                self.emit('\tmove.w\td0,d1')
                self.emit('\tlsr.w\t#8,d1')
                self.emit('\tmove.b\td1,13(a0)')
                self.emit('\ttst.w\td0')
                self.emit('\tbne.s\t.h3_go')
                self.emit('\teori.b\t#1,(a0)')
                self.emit('.h3_go:')
                self.emit('\tbra.w\tm_hp_rel')
            return
        if self.which == 'main' and a in (0xA4A0, 0xA51E):
            # Bit-exact fast-path for map_edges column copy ($A4A0 1-tile, $A51E 2-tile)
            self.emit('\tmoveq\t#0,d0')
            self.emit('\tmove.b\t1(a4,d5.w),d0')
            self.emit('\tmove.w\td0,d3')
            self.emit('\tlsl.w\t#8,d3')
            self.emit('\tadd.w\td3,d3')
            self.emit('\taddi.w\t#$4000,d3')
            self.emit('\tbtst\t#0,$7F(a4)')
            self.emit('\tbeq.s\t.me_ev')
            self.emit('\taddi.w\t#$2000,d3')
            self.emit('.me_ev:')
            self.emit('\tmoveq\t#0,d1')
            self.emit('\tmove.b\t2(a4,d5.w),d1')
            self.emit('\tmove.w\td1,d2')
            self.emit('\tandi.w\t#$000F,d2')
            self.emit('\tlsl.w\t#5,d2')
            self.emit('\tlsr.w\t#4,d1')
            self.emit('\tadd.w\td1,d1')
            self.emit('\tor.w\td1,d2')
            self.emit('\tadd.w\td2,d3')
            self.emit('\tmove.w\t#$2800,d1')
            self.emit('\tbtst\t#0,d0')
            self.emit('\tbeq.s\t.me_d0')
            self.emit('\taddi.w\t#$0400,d1')
            self.emit('.me_d0:')
            self.emit('\tadd.w\td2,d1')
            self.emit('\tmove.w\t(a6,d3.w),(a4,d1.w)')
            if a == 0xA51E:
                self.emit('\taddi.w\t#$1000,d3')
                self.emit('\taddi.w\t#$0200,d1')
                self.emit('\tmove.w\t(a6,d3.w),(a4,d1.w)')
            self.emit('\trts')
            return
        if self.which == 'main' and a == 0xA68D:
            # Bit-exact fast-path for main hit_enemies ($A68D..$A88C): 17 slots at $02D6, stride 30.
            # Hoists DSW1, invuln ($7B), player Y/X, hitbox table ($AAEF), and helper-active flag!
            assert self._rom_contiguous(0xAAEF, 0xAB4B)
            pofs = self._rom_packed_ofs(0xAAEF)
            self.emit('\tsubq.w\t#3,d5')
            self.emit('\tmove.b\t$7B(a4),d0')
            self.emit('\tandi.b\t#$C0,d0')
            self.emit('\tbne\tm_A88A')
            self.emit('\tmove.w\t#$02D6,d3')
            self.emit('m_he_rld:')
            self.emit(f'\tlea\t${pofs:04X}(a5),a1')
            self.emit('\tmove.b\t$25(a4),d6')
            self.emit('\tbtst\t#4,$7B(a4)')
            self.emit('\tbeq.s\t.he_st')
            self.emit('\ttst.b\t$7C(a4)')
            self.emit('\tbmi.s\t.he_st')
            self.emit('\tsubq.b\t#4,d6')
            self.emit('.he_st:')
            self.emit('\tmove.b\t$27(a4),d7')
            # d2: bit 0..7 = any helper active, bit 8 = DSW1 bit 6, bit 9 = ram[$7B] bit 3
            self.emit('\tmoveq\t#0,d2')
            self.emit('\tbtst\t#6,_oscar_dsw1')
            self.emit('\tbeq.s\t.he_nd')
            self.emit('\tbset\t#8,d2')
            self.emit('.he_nd:')
            self.emit('\tbtst\t#3,$7B(a4)')
            self.emit('\tbeq.s\t.he_ni')
            self.emit('\tbset\t#9,d2')
            self.emit('.he_ni:')
            self.emit('\tmove.b\t$009F(a4),d0')
            self.emit('\tandi.b\t#$C0,d0')
            self.emit('\tcmpi.b\t#$80,d0')
            self.emit('\tseq\td2')
            self.emit('\tmove.b\t$00B8(a4),d0')
            self.emit('\tandi.b\t#$C0,d0')
            self.emit('\tcmpi.b\t#$80,d0')
            self.emit('\tbne.s\t.he_h2')
            self.emit('\tst\td2')
            self.emit('.he_h2:')
            self.emit('\tmove.b\t$00D1(a4),d0')
            self.emit('\tandi.b\t#$C0,d0')
            self.emit('\tcmpi.b\t#$80,d0')
            self.emit('\tbne.s\t.he_lp')
            self.emit('\tst\td2')
            self.emit('.he_lp:')
            self.emit('\tmove.b\t(a4,d3.w),d0')
            self.emit('\tbpl\t.he_nx')
            self.emit('\tbtst\t#2,d0')
            self.emit('\tbne\tm_A88D')
            self.emit('\tbtst\t#8,d2')
            self.emit('\tbeq\t.he_nx')
            self.emit('\tbtst\t#9,d2')
            self.emit('\tbne\tm_A88A')
            self.emit('\tandi.b\t#$48,d0')
            self.emit('\tbne\t.he_nx')
            self.emit('\tmove.b\t9(a4,d3.w),d0')
            self.emit('\tor.b\t11(a4,d3.w),d0')
            self.emit('\tbne\t.he_nx')
            # Helper check (only if any helper is active)
            self.emit('\ttst.b\td2')
            self.emit('\tbeq.s\t.he_pl')
            self.emit('\tmove.w\t#$009F,d4')
            self.emit('.he_hl:')
            self.emit('\tmove.b\t(a4,d4.w),d0')
            self.emit('\tandi.b\t#$C0,d0')
            self.emit('\tcmpi.b\t#$80,d0')
            self.emit('\tbne.s\t.he_hn')
            self.emit('\tmove.b\t8(a4,d4.w),d0')
            self.emit('\tsub.b\t10(a4,d3.w),d0')
            self.emit('\tbcc.s\t.he_hy')
            self.emit('\tneg.b\td0')
            self.emit('.he_hy:')
            self.emit('\tcmpi.b\t#8,d0')
            self.emit('\tbcc.s\t.he_ht')
            self.emit('\tmove.b\t10(a4,d4.w),d0')
            self.emit('\tsub.b\t12(a4,d3.w),d0')
            self.emit('\tbcc.s\t.he_hx')
            self.emit('\tneg.b\td0')
            self.emit('.he_hx:')
            self.emit('\tcmpi.b\t#8,d0')
            self.emit('\tbcs.s\t.he_hk')
            self.emit('.he_ht:')
            self.emit('\tcmpi.b\t#8,1(a4,d3.w)')
            self.emit('\tbne.s\t.he_hn')
            self.emit('\tmove.w\t26(a4,d3.w),d1')
            self.emit('\tbeq.s\t.he_hn')
            self.emit('\tmove.b\t8(a4,d4.w),d0')
            self.emit('\tsub.b\t8(a4,d1.w),d0')
            self.emit('\tbcc.s\t.he_ty')
            self.emit('\tneg.b\td0')
            self.emit('.he_ty:')
            self.emit('\tcmpi.b\t#8,d0')
            self.emit('\tbcc.s\t.he_hn')
            self.emit('\tmove.b\t10(a4,d4.w),d0')
            self.emit('\tsub.b\t10(a4,d1.w),d0')
            self.emit('\tbcc.s\t.he_tx')
            self.emit('\tneg.b\td0')
            self.emit('.he_tx:')
            self.emit('\tcmpi.b\t#8,d0')
            self.emit('\tbcc.s\t.he_hn')
            self.emit('.he_hk:')
            self.emit('\tori.b\t#$40,(a4,d4.w)')
            self.emit('\tclr.b\t19(a4,d4.w)')
            self.emit('\tbra\tm_A88A')
            self.emit('.he_hn:')
            self.emit('\taddi.w\t#25,d4')
            self.emit('\tcmpi.w\t#$00EA,d4')
            self.emit('\tbne.s\t.he_hl')
            # Player hitbox check
            self.emit('.he_pl:')
            self.emit('\tmoveq\t#0,d1')
            self.emit('\tmove.b\t1(a4,d3.w),d1')
            self.emit('\tadd.w\td1,d1')
            self.emit('\tmove.b\td6,d0')
            self.emit('\tsub.b\t10(a4,d3.w),d0')
            self.emit('\tbcc.s\t.he_py')
            self.emit('\tneg.b\td0')
            self.emit('.he_py:')
            self.emit('\tcmp.b\t(a1,d1.w),d0')
            self.emit('\tbcc.s\t.he_tl')
            self.emit('\tmove.b\td7,d0')
            self.emit('\tsub.b\t12(a4,d3.w),d0')
            self.emit('\tbcc.s\t.he_px')
            self.emit('\tneg.b\td0')
            self.emit('.he_px:')
            self.emit('\tcmp.b\t1(a1,d1.w),d0')
            self.emit('\tbcs\tm_A759')
            # Enemy type 8 tail check against player (uses raw ram[$25])
            self.emit('.he_tl:')
            self.emit('\tcmpi.b\t#8,1(a4,d3.w)')
            self.emit('\tbne.s\t.he_nx')
            self.emit('\tmove.w\t26(a4,d3.w),d4')
            self.emit('\tbeq.s\t.he_nx')
            self.emit('\tmove.b\t$25(a4),d0')
            self.emit('\tsub.b\t8(a4,d4.w),d0')
            self.emit('\tbcc.s\t.he_qy')
            self.emit('\tneg.b\td0')
            self.emit('.he_qy:')
            self.emit('\tcmpi.b\t#8,d0')
            self.emit('\tbcc.s\t.he_nx')
            self.emit('\tmove.b\td7,d0')
            self.emit('\tsub.b\t10(a4,d4.w),d0')
            self.emit('\tbcc.s\t.he_qx')
            self.emit('\tneg.b\td0')
            self.emit('.he_qx:')
            self.emit('\tcmpi.b\t#8,d0')
            self.emit('\tbcs\tm_A82C')
            self.emit('.he_nx:')
            self.emit('\taddi.w\t#30,d3')
            self.emit('\tcmpi.w\t#$04D4,d3')
            self.emit('\tbne\t.he_lp')
            self.emit('\tbra\tm_A88A')
            return
        if self.which == 'main' and a == 0xA880:
            # Re-entry from item pickup (m_A88D): advance enemy slot and reload cached state
            self.emit('\taddi.w\t#30,d3')
            self.emit('\tcmpi.w\t#$04D4,d3')
            self.emit('\tbne\tm_he_rld')
            return
        if self.which == 'main' and a == 0xA88A:
            self.emit('\taddq.w\t#3,d5')
            self.emit('\trts')
            return
        if self.which == 'main' and a == 0xAB73:
            # Bit-exact fast-path for main hit_enemy_shots ($AB73..$AC02):
            # Hoists player Y/X/half-height & helper-active check outside the 12-shot loop!
            self.emit('\tsubq.w\t#1,d5')
            self.emit('\tmove.b\t$7B(a4),d0')
            self.emit('\tandi.b\t#$C8,d0')
            self.emit('\tbne\tm_AC6D')
            # Precompute player Y (d6.b), player half-height ((a4,d5.w)), player X (d7.b)
            self.emit('\tmove.b\t$25(a4),d6')
            self.emit('\tmoveq\t#16,d1')
            self.emit('\tbtst\t#4,$7B(a4)')
            self.emit('\tbeq.s\t.hes_st')
            self.emit('\ttst.b\t$7C(a4)')
            self.emit('\tbmi.s\t.hes_st')
            self.emit('\tsubq.b\t#4,d6')
            self.emit('\tmoveq\t#12,d1')
            self.emit('.hes_st:')
            self.emit('\tmove.b\td1,(a4,d5.w)')
            self.emit('\tmove.b\t$27(a4),d7')
            # Quick check whether any of the 3 helpers ($009F, $00B8, $00D1) is active & alive
            self.emit('\tmoveq\t#0,d2')
            self.emit('\tmove.b\t$009F(a4),d0')
            self.emit('\tand.b\t#$C0,d0')
            self.emit('\tcmpi.b\t#$80,d0')
            self.emit('\tseq\td2')
            self.emit('\tmove.b\t$00B8(a4),d0')
            self.emit('\tand.b\t#$C0,d0')
            self.emit('\tcmpi.b\t#$80,d0')
            self.emit('\tbne.s\t.hes_h2')
            self.emit('\tst\td2')
            self.emit('.hes_h2:')
            self.emit('\tmove.b\t$00D1(a4),d0')
            self.emit('\tand.b\t#$C0,d0')
            self.emit('\tcmpi.b\t#$80,d0')
            self.emit('\tbne.s\t.hes_go')
            self.emit('\tst\td2')
            self.emit('.hes_go:')
            self.emit('\tmove.w\t#$01AA,d3')
            self.emit('.hes_lp:')
            self.emit('\tmove.b\t(a4,d3.w),d0')
            self.emit('\tandi.b\t#$C0,d0')
            self.emit('\tcmpi.b\t#$80,d0')
            self.emit('\tbne.s\t.hes_nx')
            self.emit('\tmove.b\t8(a4,d3.w),d0')
            self.emit('\tor.b\t10(a4,d3.w),d0')
            self.emit('\tbne.s\t.hes_nx')
            self.emit('\ttst.b\td2')
            self.emit('\tbeq.s\t.hes_pl')
            self.emit('\tmove.w\t#$009F,d4')
            self.emit('.hes_hl:')
            self.emit('\tmove.b\t(a4,d4.w),d0')
            self.emit('\tandi.b\t#$C0,d0')
            self.emit('\tcmpi.b\t#$80,d0')
            self.emit('\tbne.s\t.hes_hn')
            self.emit('\tmove.b\t8(a4,d4.w),d0')
            self.emit('\tsub.b\t9(a4,d3.w),d0')
            self.emit('\tbcc.s\t.hes_hy')
            self.emit('\tneg.b\td0')
            self.emit('.hes_hy:')
            self.emit('\tcmpi.b\t#$06,d0')
            self.emit('\tbcc.s\t.hes_hn')
            self.emit('\tmove.b\t10(a4,d4.w),d0')
            self.emit('\tsub.b\t11(a4,d3.w),d0')
            self.emit('\tbcc.s\t.hes_hx')
            self.emit('\tneg.b\td0')
            self.emit('.hes_hx:')
            self.emit('\tcmpi.b\t#$06,d0')
            self.emit('\tbcs\tm_ABBA')
            self.emit('.hes_hn:')
            self.emit('\taddi.w\t#25,d4')
            self.emit('\tcmpi.w\t#$00EA,d4')
            self.emit('\tbne.s\t.hes_hl')
            self.emit('.hes_pl:')
            self.emit('\tmove.b\td6,d0')
            self.emit('\tsub.b\t9(a4,d3.w),d0')
            self.emit('\tbcc.s\t.hes_py')
            self.emit('\tneg.b\td0')
            self.emit('.hes_py:')
            self.emit('\tcmp.b\t(a4,d5.w),d0')
            self.emit('\tbcc.s\t.hes_nx')
            self.emit('\tmove.b\td7,d0')
            self.emit('\tsub.b\t11(a4,d3.w),d0')
            self.emit('\tbcc.s\t.hes_px')
            self.emit('\tneg.b\td0')
            self.emit('.hes_px:')
            self.emit('\tcmpi.b\t#$08,d0')
            self.emit('\tbcs\tm_AC04')
            self.emit('.hes_nx:')
            self.emit('\taddi.w\t#25,d3')
            self.emit('\tcmpi.w\t#$02D6,d3')
            self.emit('\tbne.s\t.hes_lp')
            self.emit('\tbra\tm_AC6D')
            return
        if self.which == 'main' and a == 0xE83B:
            # Bit-exact fast-path for sprites_sparks ($E83B..$E88C): 20 slots at $05D2, stride 16
            self.emit('\tlea\t$05D2(a4),a0')
            self.emit('\tlea\t(a4,d3.w),a1')
            self.emit('\tmoveq\t#19,d7')
            self.emit('.ms_lp:')
            self.emit('\ttst.b\t(a0)')
            self.emit('\tbpl.s\t.ms_nx')
            self.emit('\tmove.b\t7(a0),d0')
            self.emit('\tmove.b\t8(a0),d1')
            self.emit('\tmoveq\t#0,d6')
            self.emit('\tsub.b\t#$10,d1')
            self.emit('\tsubx.b\td6,d0')
            self.emit('\tandi.b\t#$01,d0')
            self.emit('\tmove.b\td0,d2')
            self.emit('\tori.b\t#$88,d0')
            self.emit('\tmove.b\td0,(a1)')
            self.emit('\tmove.b\td1,1(a1)')
            self.emit('\tmove.b\t9(a0),4(a1)')
            self.emit('\tmove.b\t10(a0),5(a1)')
            self.emit('\tmoveq\t#0,d6')
            self.emit('\tmove.b\t15(a0),d6')
            self.emit('\tandi.b\t#$06,d6')
            self.emit('\tmove.w\t.ms_tab(pc,d6.w),d6')
            self.emit('\tmove.w\td6,d0')
            self.emit('\tror.w\t#8,d0')
            self.emit('\tmove.b\td0,2(a1)')
            self.emit('\tmove.b\td6,3(a1)')
            self.emit('\tori.b\t#$A8,d2')
            self.emit('\tmove.b\td2,8(a1)')
            self.emit('\tmove.b\td1,9(a1)')
            self.emit('\tmove.b\td0,10(a1)')
            self.emit('\tmove.b\td6,11(a1)')
            self.emit('\tmove.b\t9(a0),d0')
            self.emit('\tmove.b\t10(a0),d1')
            self.emit('\tmoveq\t#0,d6')
            self.emit('\tsub.b\t#$10,d1')
            self.emit('\tsubx.b\td6,d0')
            self.emit('\tandi.b\t#$01,d0')
            self.emit('\tmove.b\td0,12(a1)')
            self.emit('\tmove.b\td1,13(a1)')
            self.emit('\taddq.b\t#2,$41(a4)')
            self.emit('\tlea\t16(a1),a1')
            self.emit('.ms_nx:')
            self.emit('\tlea\t16(a0),a0')
            self.emit('\tdbra\td7,.ms_lp')
            self.emit('\tsuba.l\ta4,a1')
            self.emit('\tmove.w\ta1,d3')
            self.emit('\tmove.w\t#$0712,d4')
            self.emit('\trts')
            self.emit('\tcnop\t0,2')
            self.emit('.ms_tab:\tdc.w\t$0222,$023E,$02AE,$02FE')
            return
        if self.which == 'main' and a == 0xACB3:
            # Bit-exact fast-path for main sprites_shots ($ACB3..$AF03): 3 slots at $00EA, stride 24
            self.emit('\tmove.w\t#$00EA,d4')
            return
        if self.which == 'main' and a == 0xACB7:
            assert self._rom_contiguous(0xB507, 0xB52D)
            p_t0 = self._rom_packed_ofs(0xB507)
            p_t1 = self._rom_packed_ofs(0xB50D)
            p_ex = self._rom_packed_ofs(0xB521)
            self.emit('\tlea\t(a4,d4.w),a0')
            self.emit('\tmove.b\t(a0),d0')
            self.emit('\tbpl\tm_AEF8')
            self.emit('\tbtst\t#6,d0')
            self.emit('\tbeq.s\t.sh_act')
            # Dying shot
            self.emit('\tcmpi.b\t#2,1(a0)')
            self.emit('\tbeq\tm_AD00')
            self.emit('\tlea\t(a4,d3.w),a1')
            self.emit('\tmove.w\t8(a0),d0')
            self.emit('\tsubq.w\t#8,d0')
            self.emit('\tandi.w\t#$01FF,d0')
            self.emit('\tori.w\t#$8000,d0')
            self.emit('\tmove.w\td0,(a1)')
            self.emit('\tmove.w\t10(a0),d0')
            self.emit('\tsubq.w\t#8,d0')
            self.emit('\tandi.w\t#$01FF,d0')
            self.emit('\tmove.w\td0,4(a1)')
            self.emit('\tmoveq\t#0,d2')
            self.emit('\tmove.b\t21(a0),d2')
            self.emit('\tandi.b\t#3,d2')
            self.emit('\tadd.w\td2,d2')
            self.emit(f'\tlea\t${p_ex:04X}(a5),a1')
            self.emit('\tmove.b\t(a1,d2.w),d0')
            self.emit('\tlsl.w\t#8,d0')
            self.emit('\tmove.b\t1(a1,d2.w),d0')
            self.emit('\tlea\t(a4,d3.w),a1')
            self.emit('\tmove.w\td0,2(a1)')
            self.emit('\taddq.b\t#1,$41(a4)')
            self.emit('\taddq.w\t#8,d3')
            self.emit('\tbra\tm_AEF8')
            # Active shot
            self.emit('.sh_act:')
            self.emit('\tmove.b\t1(a0),d1')
            self.emit('\tcmpi.b\t#2,d1')
            self.emit('\tbeq\tm_ADD7')
            self.emit('\tlea\t(a4,d3.w),a1')
            self.emit('\tmove.w\t8(a0),d0')
            self.emit('\tsubq.w\t#8,d0')
            self.emit('\tandi.w\t#$01FF,d0')
            self.emit('\tori.w\t#$8000,d0')
            self.emit('\ttst.b\t20(a0)')
            self.emit('\tbpl.s\t.sh_nf')
            self.emit('\tori.w\t#$2000,d0')
            self.emit('.sh_nf:')
            self.emit('\tmove.w\td0,(a1)')
            self.emit('\tmove.w\t10(a0),d0')
            self.emit('\tsubq.w\t#8,d0')
            self.emit('\tandi.w\t#$01FF,d0')
            self.emit('\tmove.w\td0,4(a1)')
            self.emit('\tmoveq\t#0,d2')
            self.emit('\tmove.b\t22(a0),d2')
            self.emit('\tandi.b\t#3,d2')
            self.emit('\ttst.b\td1')
            self.emit('\tbne.s\t.sh_t1')
            self.emit('\tcmpi.b\t#3,d2')
            self.emit('\tbcs.s\t.sh_t0')
            self.emit('\tmoveq\t#0,d2')
            self.emit('.sh_t0:')
            self.emit('\tadd.w\td2,d2')
            self.emit(f'\tlea\t${p_t0:04X}(a5),a1')
            self.emit('\tbra.s\t.sh_wr')
            self.emit('.sh_t1:')
            self.emit('\tadd.w\td2,d2')
            self.emit(f'\tlea\t${p_t1:04X}(a5),a1')
            self.emit('.sh_wr:')
            self.emit('\tmove.b\t(a1,d2.w),d0')
            self.emit('\tlsl.w\t#8,d0')
            self.emit('\tmove.b\t1(a1,d2.w),d0')
            self.emit('\tlea\t(a4,d3.w),a1')
            self.emit('\tmove.w\td0,2(a1)')
            self.emit('\taddq.b\t#1,$41(a4)')
            self.emit('\taddq.w\t#8,d3')
            self.emit('\tcmpi.b\t#4,22(a0)')
            self.emit('\tbls\tm_AEA3')
            self.emit('\tbra\tm_AEF8')
            return
        if self.which == 'main' and a == 0xAEF8:
            self.emit('\taddi.w\t#24,d4')
            self.emit('\tcmpi.w\t#$0132,d4')
            self.emit('\tbne\tm_ACB7')
            self.emit('\trts')
            return
        if self.which == 'main' and a == 0xAF0C:
            # Bit-exact fast-path for main sprites_bombs ($AF0C..$AFDE): 2 slots at $0132, stride 24 (even!)
            assert self._rom_contiguous(0xAFDF, 0xAFE8)
            assert self._rom_contiguous(0xB525, 0xB544)
            p_afdf = self._rom_packed_ofs(0xAFDF)
            p_b525 = self._rom_packed_ofs(0xB525)
            p_b535 = self._rom_packed_ofs(0xB535)
            p_b53d = self._rom_packed_ofs(0xB53D)
            self.emit('\tmove.w\t#$0132,d4')
            self.emit('.bm_lp:')
            self.emit('\tlea\t(a4,d4.w),a0')
            self.emit('\tmove.b\t(a0),d0')
            self.emit('\tbpl.w\t.bm_nx')
            self.emit('\tlea\t(a4,d3.w),a1')
            self.emit('\tbtst\t#6,d0')
            self.emit('\tbeq.s\t.bm_act')
            # Dying bomb: 2-sprite explosion pair
            self.emit('\tmove.w\t8(a0),d0')
            self.emit('\tsubi.w\t#16,d0')
            self.emit('\tandi.w\t#$01FF,d0')
            self.emit('\tori.w\t#$8800,d0')
            self.emit('\tmove.w\td0,(a1)')
            self.emit('\tmove.w\td0,8(a1)')
            self.emit('\tmove.w\t10(a0),d1')
            self.emit('\tmove.w\td1,4(a1)')
            self.emit('\tsubi.w\t#16,d1')
            self.emit('\tandi.w\t#$01FF,d1')
            self.emit('\tmove.w\td1,12(a1)')
            self.emit('\tmoveq\t#0,d2')
            self.emit('\tmove.b\t21(a0),d2')
            self.emit('\tandi.b\t#$0C,d2')
            self.emit('\tlsr.b\t#1,d2')
            self.emit(f'\taddi.w\t#${p_b535:04X},d2')
            self.emit('\tmove.b\t(a5,d2.w),2(a1)')
            self.emit('\tmove.b\t1(a5,d2.w),3(a1)')
            self.emit('\tmove.b\t8(a5,d2.w),10(a1)')
            self.emit('\tmove.b\t9(a5,d2.w),11(a1)')
            self.emit('\taddq.b\t#2,$41(a4)')
            self.emit('\taddi.w\t#16,d3')
            self.emit('\tbra.s\t.bm_nx')
            self.emit('.bm_act:')
            self.emit('\tmove.w\t8(a0),d0')
            self.emit('\tsubq.w\t#8,d0')
            self.emit('\tandi.w\t#$01FF,d0')
            self.emit('\tmoveq\t#0,d2')
            self.emit('\tmove.b\t20(a0),d2')
            self.emit('\tmove.b\td2,d1')
            self.emit('\tandi.b\t#$0F,d2')
            self.emit('\ttst.b\td1')
            self.emit('\tbpl.s\t.bm_t0')
            self.emit('\taddq.w\t#5,d2')
            self.emit('.bm_t0:')
            self.emit(f'\taddi.w\t#${p_afdf:04X},d2')
            self.emit('\tmove.b\t(a5,d2.w),d1')
            self.emit('\tlsl.w\t#8,d1')
            self.emit('\tor.w\td1,d0')
            self.emit('\tmove.w\td0,(a1)')
            self.emit('\tmove.w\t10(a0),d0')
            self.emit('\tsubq.w\t#8,d0')
            self.emit('\tandi.w\t#$01FF,d0')
            self.emit('\tmove.w\td0,4(a1)')
            self.emit('\tcmpi.b\t#3,1(a0)')
            self.emit('\tbne.s\t.bm_tb')
            self.emit('\tmove.b\t20(a0),d1')
            self.emit('\tandi.b\t#$0F,d1')
            self.emit('\tcmpi.b\t#2,d1')
            self.emit('\tbhi.s\t.bm_3f')
            self.emit('\tmove.w\t#$00B3,2(a1)')
            self.emit('\tbra.s\t.bm_dn')
            self.emit('.bm_3f:')
            self.emit('\tmove.w\t#$003F,2(a1)')
            self.emit('\tbra.s\t.bm_dn')
            self.emit('.bm_tb:')
            self.emit('\tmoveq\t#0,d2')
            self.emit('\tmove.b\t22(a0),d2')
            self.emit('\tandi.b\t#$0C,d2')
            self.emit('\tlsr.b\t#1,d2')
            self.emit(f'\taddi.w\t#${p_b525:04X},d2')
            self.emit('\tmove.b\t(a5,d2.w),2(a1)')
            self.emit('\tmove.b\t1(a5,d2.w),3(a1)')
            self.emit('.bm_dn:')
            self.emit('\taddq.b\t#1,$41(a4)')
            self.emit('\taddq.w\t#8,d3')
            self.emit('.bm_nx:')
            self.emit('\taddi.w\t#24,d4')
            self.emit('\tcmpi.w\t#$0162,d4')
            self.emit('\tbne.w\t.bm_lp')
            self.emit('\trts')
            return
        if self.which == 'main' and a == 0xB301:
            # Bit-exact fast-path for main sprites_helpers ($B301..$B37D): 3 slots at $009F, stride 25 (odd-safe!)
            assert self._rom_contiguous(0xB37E, 0xB38B)
            p_b37e = self._rom_packed_ofs(0xB37E)
            p_b385 = self._rom_packed_ofs(0xB385)
            self.emit('\tmove.w\t#$009F,d4')
            self.emit('\tmove.b\t(a4,d5.w),d7')
            self.emit('.hl_lp:')
            self.emit('\tlea\t(a4,d4.w),a0')
            self.emit('\tmove.b\t(a0),d0')
            self.emit('\tbpl.s\t.hl_nx')
            self.emit('\tmove.b\td0,d1')
            self.emit('\tandi.b\t#1,d1')
            self.emit('\tcmp.b\td7,d1')
            self.emit('\tbne.s\t.hl_nx')
            self.emit('\tlea\t(a4,d3.w),a1')
            self.emit('\tmove.b\t7(a0),d1')
            self.emit('\tlsl.w\t#8,d1')
            self.emit('\tmove.b\t8(a0),d1')
            self.emit('\tsubq.w\t#8,d1')
            self.emit('\tandi.w\t#$01FF,d1')
            self.emit('\tmove.b\t9(a0),d6')
            self.emit('\tlsl.w\t#8,d6')
            self.emit('\tmove.b\t10(a0),d6')
            self.emit('\tsubq.w\t#8,d6')
            self.emit('\tandi.w\t#$01FF,d6')
            self.emit('\tmove.w\td6,4(a1)')
            self.emit('\tbtst\t#6,d0')
            self.emit('\tbeq.s\t.hl_ac')
            # Dying helper
            self.emit('\tmoveq\t#0,d2')
            self.emit('\tmove.b\t19(a0),d2')
            self.emit('\tandi.b\t#$1C,d2')
            self.emit('\tlsr.b\t#2,d2')
            self.emit(f'\taddi.w\t#${p_b37e:04X},d2')
            self.emit('\tmove.b\t(a5,d2.w),d6')
            self.emit('\tlsl.w\t#8,d6')
            self.emit('\tor.w\td6,d1')
            self.emit('\tmove.w\td1,(a1)')
            self.emit('\tmove.b\t#2,2(a1)')
            self.emit('\tmove.b\t7(a5,d2.w),3(a1)')
            self.emit('\tbra.s\t.hl_dn')
            self.emit('.hl_ac:')
            self.emit('\tori.w\t#$8000,d1')
            self.emit('\tmove.w\td1,(a1)')
            self.emit('\tmoveq\t#0,d2')
            self.emit('\tmove.b\t20(a0),d2')
            self.emit('\tandi.b\t#$0E,d2')
            self.emit('\tlsr.b\t#1,d2')
            self.emit('\taddi.w\t#$00A2,d2')
            self.emit('\tmove.w\td2,2(a1)')
            self.emit('.hl_dn:')
            self.emit('\taddq.b\t#1,$41(a4)')
            self.emit('\taddq.w\t#8,d3')
            self.emit('.hl_nx:')
            self.emit('\taddi.w\t#25,d4')
            self.emit('\tcmpi.w\t#$00EA,d4')
            self.emit('\tbne.s\t.hl_lp')
            self.emit('\trts')
            return
        if self.which == 'main' and a == 0xB38C:
            # Bit-exact fast-path for main sprites_helper_shots ($B38C..$B4FA): 3 slots at $0162, stride 24 (even!)
            assert self._rom_contiguous(0xB4FB, 0xB544)
            p_b4fb = self._rom_packed_ofs(0xB4FB)
            p_b505 = self._rom_packed_ofs(0xB505)
            p_b51d = self._rom_packed_ofs(0xB51D)
            p_b525 = self._rom_packed_ofs(0xB525)
            p_b535 = self._rom_packed_ofs(0xB535)
            p_b53d = self._rom_packed_ofs(0xB53D)
            self.emit('\tmove.w\t#$0162,d4')
            self.emit('\tmove.b\t(a4,d5.w),d7')
            self.emit('.hs_lp:')
            self.emit('\tlea\t(a4,d4.w),a0')
            self.emit('\tmove.b\t(a0),d0')
            self.emit('\tbpl.w\t.hs_nx')
            self.emit('\tmove.b\td0,d1')
            self.emit('\tandi.b\t#1,d1')
            self.emit('\tcmp.b\td7,d1')
            self.emit('\tbne.w\t.hs_nx')
            self.emit('\tbtst\t#6,d0')
            self.emit('\tbeq.s\t.hs_ac')
            # Dying helper shot: 2-sprite explosion pair
            self.emit('\tlea\t(a4,d3.w),a1')
            self.emit('\tmove.w\t8(a0),d0')
            self.emit('\tsubi.w\t#16,d0')
            self.emit('\tandi.w\t#$01FF,d0')
            self.emit('\tori.w\t#$8800,d0')
            self.emit('\tmove.w\td0,(a1)')
            self.emit('\tmove.w\td0,8(a1)')
            self.emit('\tmove.w\t10(a0),d1')
            self.emit('\tmove.w\td1,4(a1)')
            self.emit('\tsubi.w\t#16,d1')
            self.emit('\tandi.w\t#$01FF,d1')
            self.emit('\tmove.w\td1,12(a1)')
            self.emit('\tmoveq\t#0,d2')
            self.emit('\tmove.b\t21(a0),d2')
            self.emit('\tandi.b\t#$0C,d2')
            self.emit('\tlsr.b\t#1,d2')
            self.emit(f'\taddi.w\t#${p_b535:04X},d2')
            self.emit('\tmove.b\t(a5,d2.w),2(a1)')
            self.emit('\tmove.b\t1(a5,d2.w),3(a1)')
            self.emit('\tmove.b\t8(a5,d2.w),10(a1)')
            self.emit('\tmove.b\t9(a5,d2.w),11(a1)')
            self.emit('\taddq.b\t#2,$41(a4)')
            self.emit('\taddi.w\t#16,d3')
            self.emit('\tbra.w\t.hs_nx')
            # Active helper shot
            self.emit('.hs_ac:')
            self.emit('\tcmpi.b\t#4,22(a0)')
            self.emit('\tbhi.s\t.hs_bd')
            # Muzzle flash at owning helper position (odd-safe reads from $009F + 25*idx!)
            self.emit('\tmove.b\t18(a0),d2')
            self.emit('\tmove.b\td2,10(a4,d5.w)')
            self.emit('\tlea\t$009F(a4),a1')
            self.emit('\ttst.b\td2')
            self.emit('\tbeq.s\t.hs_h0')
            self.emit('\tlea\t25(a1),a1')
            self.emit('\tcmpi.b\t#1,d2')
            self.emit('\tbeq.s\t.hs_h0')
            self.emit('\tlea\t25(a1),a1')
            self.emit('.hs_h0:')
            self.emit('\tmove.b\t7(a1),d0')
            self.emit('\tlsl.w\t#8,d0')
            self.emit('\tmove.b\t8(a1),d0')
            self.emit('\tsubq.w\t#8,d0')
            self.emit('\tandi.w\t#$01FF,d0')
            self.emit('\tori.w\t#$8000,d0')
            self.emit('\tmove.b\t9(a1),d1')
            self.emit('\tlsl.w\t#8,d1')
            self.emit('\tmove.b\t10(a1),d1')
            self.emit('\tsubq.w\t#8,d1')
            self.emit('\tandi.w\t#$01FF,d1')
            self.emit('\tlea\t(a4,d3.w),a1')
            self.emit('\tmove.w\td0,(a1)')
            self.emit('\tmove.w\td1,4(a1)')
            self.emit('\tmoveq\t#0,d2')
            self.emit('\tmove.b\t22(a0),d2')
            self.emit('\tsubq.b\t#1,d2')
            self.emit('\tlsr.b\t#1,d2')
            self.emit(f'\taddi.w\t#${p_b505:04X},d2')
            self.emit('\tmove.b\t#2,2(a1)')
            self.emit('\tmove.b\t(a5,d2.w),3(a1)')
            self.emit('\taddq.b\t#1,$41(a4)')
            self.emit('\taddq.w\t#8,d3')
            # Shot body
            self.emit('.hs_bd:')
            self.emit('\tlea\t(a4,d3.w),a1')
            self.emit('\tmove.b\t1(a0),d0')
            self.emit('\tandi.b\t#3,d0')
            self.emit('\tcmpi.b\t#1,d0')
            self.emit('\tbne.s\t.hs_wv')
            # Standard helper laser
            self.emit('\tmove.w\t8(a0),d0')
            self.emit('\tsubq.w\t#8,d0')
            self.emit('\tandi.w\t#$01FF,d0')
            self.emit('\ttst.b\t20(a0)')
            self.emit('\tbmi.s\t.hs_fl')
            self.emit('\tori.w\t#$8000,d0')
            self.emit('\tbra.s\t.hs_f2')
            self.emit('.hs_fl:')
            self.emit('\tori.w\t#$A000,d0')
            self.emit('.hs_f2:')
            self.emit('\tmove.w\td0,(a1)')
            self.emit('\tmove.w\t10(a0),d0')
            self.emit('\tsubq.w\t#8,d0')
            self.emit('\tandi.w\t#$01FF,d0')
            self.emit('\tori.w\t#$3000,d0')
            self.emit('\tmove.w\td0,4(a1)')
            self.emit('\tmoveq\t#0,d2')
            self.emit('\tmove.b\t22(a0),d2')
            self.emit('\tandi.b\t#1,d2')
            self.emit('\tadd.w\td2,d2')
            self.emit(f'\taddi.w\t#${p_b51d:04X},d2')
            self.emit('\tmove.b\t(a5,d2.w),2(a1)')
            self.emit('\tmove.b\t1(a5,d2.w),3(a1)')
            self.emit('\tbra.s\t.hs_dn')
            # Wave / missile helper shot
            self.emit('.hs_wv:')
            self.emit('\tmove.w\t8(a0),d0')
            self.emit('\tsubq.w\t#8,d0')
            self.emit('\tandi.w\t#$01FF,d0')
            self.emit('\tmoveq\t#0,d2')
            self.emit('\tmove.b\t20(a0),d2')
            self.emit('\tmove.b\td2,d1')
            self.emit('\tandi.b\t#$0F,d2')
            self.emit('\ttst.b\td1')
            self.emit('\tbpl.s\t.hs_t0')
            self.emit('\taddq.w\t#5,d2')
            self.emit('.hs_t0:')
            self.emit(f'\taddi.w\t#${p_b4fb:04X},d2')
            self.emit('\tmove.b\t(a5,d2.w),d1')
            self.emit('\tlsl.w\t#8,d1')
            self.emit('\tor.w\td1,d0')
            self.emit('\tmove.w\td0,(a1)')
            self.emit('\tmove.w\t10(a0),d0')
            self.emit('\tsubq.w\t#8,d0')
            self.emit('\tandi.w\t#$01FF,d0')
            self.emit('\tmove.w\td0,4(a1)')
            self.emit('\tcmpi.b\t#7,1(a0)')
            self.emit('\tbne.s\t.hs_tb')
            self.emit('\tmove.b\t20(a0),d1')
            self.emit('\tandi.b\t#$0F,d1')
            self.emit('\tcmpi.b\t#2,d1')
            self.emit('\tbhi.s\t.hs_3f')
            self.emit('\tmove.w\t#$00B3,2(a1)')
            self.emit('\tbra.s\t.hs_dn')
            self.emit('.hs_3f:')
            self.emit('\tmove.w\t#$003F,2(a1)')
            self.emit('\tbra.s\t.hs_dn')
            self.emit('.hs_tb:')
            self.emit('\tmoveq\t#0,d2')
            self.emit('\tmove.b\t22(a0),d2')
            self.emit('\tandi.b\t#$0C,d2')
            self.emit('\tlsr.b\t#1,d2')
            self.emit(f'\taddi.w\t#${p_b525:04X},d2')
            self.emit('\tmove.b\t(a5,d2.w),2(a1)')
            self.emit('\tmove.b\t1(a5,d2.w),3(a1)')
            self.emit('.hs_dn:')
            self.emit('\taddq.b\t#1,$41(a4)')
            self.emit('\taddq.w\t#8,d3')
            self.emit('.hs_nx:')
            self.emit('\taddi.w\t#24,d4')
            self.emit('\tcmpi.w\t#$01AA,d4')
            self.emit('\tbne.w\t.hs_lp')
            self.emit('\trts')
            return
        if self.which == 'main' and a == 0xB545:
            # Bit-exact fast-path for main sprites_lifts ($B545..$B5A2): 11 slots at $04D4, stride 19
            self.emit('\tcmpi.b\t#4,$7F(a4)')
            self.emit('\tbcs.s\t.sl_rt')
            self.emit('\tmove.w\t#$04D4,d4')
            self.emit('.sl_lp:')
            self.emit('\tlea\t(a4,d4.w),a0')
            self.emit('\tmove.b\t(a0),d0')
            self.emit('\tandi.b\t#$E0,d0')
            self.emit('\tcmpi.b\t#$E0,d0')
            self.emit('\tbne.s\t.sl_nx')
            self.emit('\tbtst\t#4,(a0)')
            self.emit('\tbeq.s\t.sl_dr')
            self.emit('\tbtst\t#1,$1C(a4)')
            self.emit('\tbne.s\t.sl_nx')
            self.emit('.sl_dr:')
            self.emit('\tlea\t(a4,d3.w),a1')
            self.emit('\tmove.b\t7(a0),d0')
            self.emit('\tlsl.w\t#8,d0')
            self.emit('\tmove.b\t8(a0),d0')
            self.emit('\tsubq.w\t#8,d0')
            self.emit('\tandi.w\t#$01FF,d0')
            self.emit('\tori.w\t#$8000,d0')
            self.emit('\tmove.w\td0,(a1)')
            self.emit('\tmove.w\td0,8(a1)')
            self.emit('\tmove.b\t9(a0),d1')
            self.emit('\tlsl.w\t#8,d1')
            self.emit('\tmove.b\t10(a0),d1')
            self.emit('\tmove.w\td1,d2')
            self.emit('\tori.w\t#$5000,d2')
            self.emit('\tmove.w\td2,4(a1)')
            self.emit('\tmove.w\t#$026C,2(a1)')
            self.emit('\tsubi.w\t#16,d1')
            self.emit('\tandi.w\t#$01FF,d1')
            self.emit('\tori.w\t#$5000,d1')
            self.emit('\tmove.w\td1,12(a1)')
            self.emit('\tmove.w\t#$026D,10(a1)')
            self.emit('\taddq.b\t#2,$41(a4)')
            self.emit('\taddi.w\t#16,d3')
            self.emit('.sl_nx:')
            self.emit('\taddi.w\t#19,d4')
            self.emit('\tcmpi.w\t#$05A5,d4')
            self.emit('\tbne.s\t.sl_lp')
            self.emit('.sl_rt:')
            self.emit('\trts')
            return
        if self.which == 'main' and a == 0xB5A3:
            # Bit-exact fast-path for main sprites_enemies ($B5A3..$B61D): 17 slots at $02D6, stride 30
            assert self._rom_contiguous(0xB61F, 0xB64B)
            p_sc = self._rom_packed_ofs(0xB61F)
            self.emit('\tmove.w\t#$02D6,d4')
            self.emit('.se_lp:')
            self.emit('\tmove.b\t(a4,d4.w),d0')
            self.emit('\tbpl.s\t.se_nx')
            self.emit('\tbtst\t#3,d0')
            self.emit('\tbne.s\t.se_nx')
            self.emit('\tbtst\t#2,d0')
            self.emit('\tbne.s\t.se_it')
            self.emit('\tbtst\t#6,d0')
            self.emit('\tbne.s\t.se_dy')
            # Active enemy: save Y to 3,U (callees read 3,U!) + 68000 stack for fast restore
            self.emit('\tmove.w\td4,-(sp)')
            self.emit('\tmove.w\td4,d6')
            self.emit('\tror.w\t#8,d6')
            self.emit('\tmove.b\td6,3(a4,d5.w)')
            self.emit('\tmove.b\td4,4(a4,d5.w)')
            self.emit('\tmoveq\t#0,d2')
            self.emit('\tmove.b\t1(a4,d4.w),d2')
            self.emit('\tlsl.w\t#2,d2')
            self.emit('\tlea\tm_jtab_B64B,a0')
            self.emit('\tmove.l\t(a0,d2.w),a0')
            self.emit('\tjsr\t(a0)')
            self.emit('\tmove.w\t(sp)+,d4')
            self.emit('.se_nx:')
            self.emit('\taddi.w\t#30,d4')
            self.emit('\tcmpi.w\t#$04D4,d4')
            self.emit('\tbne.s\t.se_lp')
            self.emit('\trts')
            self.emit('.se_it:')
            self.emit('\tmove.w\td4,-(sp)')
            self.emit('\tmove.w\td4,d6')
            self.emit('\tror.w\t#8,d6')
            self.emit('\tmove.b\td6,3(a4,d5.w)')
            self.emit('\tmove.b\td4,4(a4,d5.w)')
            self.emit('\tmoveq\t#0,d2')
            self.emit('\tmove.b\t2(a4,d4.w),d2')
            self.emit('\tlsl.w\t#2,d2')
            self.emit('\tlea\tm_jtab_B6FB,a0')
            self.emit('\tmove.l\t(a0,d2.w),a0')
            self.emit('\tjsr\t(a0)')
            self.emit('\tmove.w\t(sp)+,d4')
            self.emit('\tbra.s\t.se_nx')
            self.emit('.se_dy:')
            self.emit('\tcmpi.b\t#1,22(a4,d4.w)')
            self.emit('\tbne.s\t.se_d2')
            self.emit('\tmovem.w\td3/d4,-(sp)')
            self.emit('\tmoveq\t#0,d0')
            self.emit('\tmove.b\t1(a4,d4.w),d0')
            self.emit(f'\tlea\t${p_sc:04X}(a5),a0')
            self.emit('\tmove.b\t(a0,d0.w),d1')
            self.emit('\tjsr\tm_F30A')
            self.emit('\tmovem.w\t(sp)+,d3/d4')
            self.emit('.se_d2:')
            self.emit('\tmove.w\td4,-(sp)')
            self.emit('\tmove.w\td4,d6')
            self.emit('\tror.w\t#8,d6')
            self.emit('\tmove.b\td6,3(a4,d5.w)')
            self.emit('\tmove.b\td4,4(a4,d5.w)')
            self.emit('\tmoveq\t#0,d2')
            self.emit('\tmove.b\t1(a4,d4.w),d2')
            self.emit('\tlsl.w\t#2,d2')
            self.emit('\tlea\tm_jtab_B6A3,a0')
            self.emit('\tmove.l\t(a0,d2.w),a0')
            self.emit('\tjsr\t(a0)')
            self.emit('\tmove.w\t(sp)+,d4')
            self.emit('\tbra.s\t.se_nx')
            return
        if self.which == 'main' and a == 0xB70D:
            # Bit-exact fast-path for main enemy_00_draw ($B70D..$B78D): 2-sprite 32x32 enemy pair
            assert self._rom_contiguous(0xB78E, 0xB797)
            p_b78e = self._rom_packed_ofs(0xB78E)
            self.emit('\tlea\t(a4,d4.w),a0')
            self.emit('\tlea\t(a4,d3.w),a1')
            self.emit('\tmove.b\t9(a0),d0')
            self.emit('\tlsl.w\t#8,d0')
            self.emit('\tmove.b\t10(a0),d0')
            self.emit('\tsubi.w\t#16,d0')
            self.emit('\tandi.w\t#$01FF,d0')
            self.emit('\tmove.b\t11(a0),d1')
            self.emit('\tlsl.w\t#8,d1')
            self.emit('\tmove.b\t12(a0),d1')
            self.emit('\tmove.w\td1,d6')
            self.emit('\tsubi.w\t#16,d6')
            self.emit('\tandi.w\t#$01FF,d6')
            self.emit('\tori.w\t#$1000,d6')
            self.emit('\tmove.w\td6,4(a1)')
            self.emit('\tori.w\t#$1000,d1')
            self.emit('\tmove.w\td1,12(a1)')
            self.emit('\tmoveq\t#0,d2')
            self.emit('\tmove.b\t21(a0),d2')
            self.emit(f'\taddi.w\t#${p_b78e:04X},d2')
            self.emit('\tclr.b\t2(a1)')
            self.emit('\tclr.b\t10(a1)')
            self.emit('\tbtst\t#4,(a0)')
            self.emit('\tbne.s\t.e0_fl')
            self.emit('\tori.w\t#$8800,d0')
            self.emit('\tmove.w\td0,(a1)')
            self.emit('\tmove.w\td0,8(a1)')
            self.emit('\tmove.b\t(a5,d2.w),3(a1)')
            self.emit('\tmove.b\t5(a5,d2.w),11(a1)')
            self.emit('\tbra.s\t.e0_dn')
            self.emit('.e0_fl:')
            self.emit('\tori.w\t#$A800,d0')
            self.emit('\tmove.w\td0,(a1)')
            self.emit('\tmove.w\td0,8(a1)')
            self.emit('\tmove.b\t5(a5,d2.w),3(a1)')
            self.emit('\tmove.b\t(a5,d2.w),11(a1)')
            self.emit('.e0_dn:')
            self.emit('\taddq.b\t#2,$41(a4)')
            self.emit('\taddi.w\t#16,d3')
            self.emit('\trts')
            return
        if self.which == 'main' and a == 0xE577:
            # Bit-exact fast-path for main sprites_enemy_shots ($E577..$E5D6): 12 slots at $01AA, stride 25
            self.emit('\tmove.w\t#$01AA,d4')
            self.emit('.ses_lp:')
            self.emit('\tlea\t(a4,d4.w),a0')
            self.emit('\tmove.b\t(a0),d0')
            self.emit('\tbpl.s\t.ses_nx')
            self.emit('\tmove.b\t1(a0),d1')
            self.emit('\tbtst\t#6,d0')
            self.emit('\tbeq.s\t.ses_ac')
            self.emit('\tcmpi.b\t#$0A,d1')
            self.emit('\tbeq.s\t.ses_dp')
            # Dying enemy shot explosion ($E5A5..$E5D6)
            self.emit('\tlea\t(a4,d3.w),a1')
            self.emit('\tmove.b\t8(a0),d0')
            self.emit('\tlsl.w\t#8,d0')
            self.emit('\tmove.b\t9(a0),d0')
            self.emit('\tsubq.w\t#8,d0')
            self.emit('\tandi.w\t#$01FF,d0')
            self.emit('\tori.w\t#$8000,d0')
            self.emit('\tmove.w\td0,(a1)')
            self.emit('\tmove.b\t10(a0),d0')
            self.emit('\tlsl.w\t#8,d0')
            self.emit('\tmove.b\t11(a0),d0')
            self.emit('\tsubq.w\t#8,d0')
            self.emit('\tandi.w\t#$01FF,d0')
            self.emit('\tori.w\t#$4000,d0')
            self.emit('\tmove.w\td0,4(a1)')
            self.emit('\tmoveq\t#0,d2')
            self.emit('\tmove.b\t20(a0),d2')
            self.emit('\tandi.b\t#$1C,d2')
            self.emit('\tlsr.b\t#2,d2')
            self.emit('\taddi.w\t#$0392,d2')
            self.emit('\tmove.w\td2,2(a1)')
            self.emit('\taddq.b\t#1,$41(a4)')
            self.emit('\taddq.w\t#8,d3')
            self.emit('.ses_nx:')
            self.emit('\taddi.w\t#25,d4')
            self.emit('\tcmpi.w\t#$02D6,d4')
            self.emit('\tbne.s\t.ses_lp')
            self.emit('\trts')
            self.emit('.ses_ac:')
            self.emit('\ttst.b\td1')
            self.emit('\tbeq.s\t.ses_t0')
            self.emit('\tcmpi.b\t#11,d1')
            self.emit('\tbeq.s\t.ses_t0')
            self.emit('.ses_dp:')
            self.emit('\tmove.w\td4,-(sp)')
            self.emit('\tmove.w\td4,d6')
            self.emit('\tror.w\t#8,d6')
            self.emit('\tmove.b\td6,3(a4,d5.w)')
            self.emit('\tmove.b\td4,4(a4,d5.w)')
            self.emit('\tmoveq\t#0,d2')
            self.emit('\tmove.b\td1,d2')
            self.emit('\tlsl.w\t#2,d2')
            self.emit('\tlea\tm_jtab_E5DD,a0')
            self.emit('\tmove.l\t(a0,d2.w),a0')
            self.emit('\tjsr\t(a0)')
            self.emit('\tmove.w\t(sp)+,d4')
            self.emit('\tbra.s\t.ses_nx')
            self.emit('.ses_t0:')
            self.emit('\tlea\t(a4,d3.w),a1')
            self.emit('\tmove.b\t8(a0),d0')
            self.emit('\tlsl.w\t#8,d0')
            self.emit('\tmove.b\t9(a0),d0')
            self.emit('\tsubq.w\t#8,d0')
            self.emit('\tandi.w\t#$01FF,d0')
            self.emit('\tori.w\t#$8000,d0')
            self.emit('\tmove.w\td0,(a1)')
            self.emit('\tmove.b\t10(a0),d0')
            self.emit('\tlsl.w\t#8,d0')
            self.emit('\tmove.b\t11(a0),d0')
            self.emit('\tsubq.w\t#8,d0')
            self.emit('\tandi.w\t#$01FF,d0')
            self.emit('\tori.w\t#$2000,d0')
            self.emit('\tmove.w\td0,4(a1)')
            self.emit('\tmove.w\t#$0100,d0')
            self.emit('\tmove.b\t20(a0),d1')
            self.emit('\tandi.b\t#3,d1')
            self.emit('\tmove.b\td1,d0')
            self.emit('\tmove.w\td0,2(a1)')
            self.emit('\taddq.b\t#1,$41(a4)')
            self.emit('\taddq.w\t#8,d3')
            self.emit('\tbra.s\t.ses_nx')
            return
        if self.which == 'main' and a == 0xE5F7:
            # Bit-exact fast-path for basic enemy shot drawer ($E5F7..$E61A)
            self.emit('\tlea\t(a4,d4.w),a0')
            self.emit('\tlea\t(a4,d3.w),a1')
            self.emit('\tmove.b\t8(a0),d0')
            self.emit('\tlsl.w\t#8,d0')
            self.emit('\tmove.b\t9(a0),d0')
            self.emit('\tsubq.w\t#8,d0')
            self.emit('\tandi.w\t#$01FF,d0')
            self.emit('\tori.w\t#$8000,d0')
            self.emit('\tmove.w\td0,(a1)')
            self.emit('\tmove.b\t10(a0),d0')
            self.emit('\tlsl.w\t#8,d0')
            self.emit('\tmove.b\t11(a0),d0')
            self.emit('\tsubq.w\t#8,d0')
            self.emit('\tandi.w\t#$01FF,d0')
            self.emit('\tori.w\t#$2000,d0')
            self.emit('\tmove.w\td0,4(a1)')
            self.emit('\tmove.w\t#$0100,d0')
            self.emit('\tmove.b\t20(a0),d1')
            self.emit('\tandi.b\t#3,d1')
            self.emit('\tmove.b\td1,d0')
            self.emit('\tmove.w\td0,2(a1)')
            self.emit('\taddq.b\t#1,$41(a4)')
            self.emit('\taddq.w\t#8,d3')
            self.emit('\trts')
            return
        if self.which == 'sub' and a == 0x5E20:
            # Bit-exact fast-path for sub enemy slot field clear ($5E20..$5E42): Y = d4.w (even!)
            self.emit('\tlea\t(a4,d4.w),a0')
            self.emit('\tclr.b\t9(a0)')
            self.emit('\tclr.w\t10(a0)')
            self.emit('\tclr.w\t12(a0)')
            self.emit('\tclr.w\t14(a0)')
            self.emit('\tclr.w\t16(a0)')
            self.emit('\tclr.w\t18(a0)')
            self.emit('\tclr.w\t20(a0)')
            self.emit('\tclr.w\t22(a0)')
            self.emit('\tclr.w\t24(a0)')
            self.emit('\tclr.w\t26(a0)')
            self.emit('\tclr.w\t28(a0)')
            self.emit('\trts')
            return
        if self.which == 'sub' and a == 0x6263:
            # Bit-exact fast-path for sub enemies_update ($6263..$62F4): 17 slots at $02D6, stride 30
            self.emit('\tsubq.w\t#7,d5')
            self.emit('\tmove.w\t#$02D6,d3')
            self.emit('.eu_lp:')
            self.emit('\tmove.b\t(a4,d3.w),d0')
            self.emit('\tbpl.s\t.eu_nx')
            self.emit('\tbtst\t#2,d0')
            self.emit('\tbne.s\t.eu_it')
            self.emit('\tbtst\t#6,d0')
            self.emit('\tbeq.s\t.eu_go')
            self.emit('\taddq.b\t#1,22(a4,d3.w)')
            self.emit('\tcmpi.b\t#$14,22(a4,d3.w)')
            self.emit('\tbcs.s\t.eu_go')
            self.emit('\ttst.b\t2(a4,d3.w)')
            self.emit('\tbne.s\t.eu_dr')
            self.emit('\tbtst\t#0,d0')
            self.emit('\tbeq.s\t.eu_cl')
            self.emit('\taddq.b\t#1,$44(a4)')
            self.emit('\tmove.b\t$44(a4),d0')
            self.emit('\tmove.b\t$7F(a4),d1')
            self.emit('\tcmpi.b\t#3,d1')
            self.emit('\tbne.s\t.eu_s4')
            self.emit('\tcmpi.b\t#3,d0')
            self.emit('\tbne.s\t.eu_cl')
            self.emit('\tbra.s\t.eu_sc')
            self.emit('.eu_s4:')
            self.emit('\tcmpi.b\t#4,d1')
            self.emit('\tbne.s\t.eu_sc')
            self.emit('\tcmpi.b\t#2,d0')
            self.emit('\tbne.s\t.eu_cl')
            self.emit('.eu_sc:')
            self.emit('\tori.b\t#$40,$7B(a4)')
            self.emit('.eu_cl:')
            self.emit('\tclr.b\t(a4,d3.w)')
            self.emit('\tbra.s\t.eu_nx')
            self.emit('.eu_go:')
            self.emit('\tmoveq\t#0,d2')
            self.emit('\tmove.b\t1(a4,d3.w),d2')
            self.emit('\tlsl.w\t#2,d2')
            self.emit('\tlea\ts_jtab_62F6,a0')
            self.emit('\tmove.l\t(a0,d2.w),a0')
            self.emit('\tjsr\t(a0)')
            self.emit('.eu_nx:')
            self.emit('\taddi.w\t#30,d3')
            self.emit('\tcmpi.w\t#$04D4,d3')
            self.emit('\tbne.s\t.eu_lp')
            self.emit('\taddq.w\t#7,d5')
            self.emit('\trts')
            self.emit('.eu_it:')
            self.emit('\tmoveq\t#0,d2')
            self.emit('\tmove.b\t2(a4,d3.w),d2')
            self.emit('\tlsl.w\t#2,d2')
            self.emit('\tlea\ts_jtab_634E,a0')
            self.emit('\tmove.l\t(a0,d2.w),a0')
            self.emit('\tjsr\t(a0)')
            self.emit('\tbra.s\t.eu_nx')
            self.emit('.eu_dr:')
            # Convert dying enemy to pickup item ($62C8..$62F4)
            self.emit('\tlea\t(a4,d3.w),a0')
            self.emit('\tmove.b\t#$84,(a0)')
            self.emit('\tclr.b\t13(a0)')
            self.emit('\tclr.w\t14(a0)')
            self.emit('\tclr.w\t16(a0)')
            self.emit('\tclr.w\t18(a0)')
            self.emit('\tclr.w\t20(a0)')
            self.emit('\tclr.w\t22(a0)')
            self.emit('\tclr.w\t24(a0)')
            self.emit('\tclr.w\t26(a0)')
            self.emit('\tclr.w\t28(a0)')
            self.emit('\tcmpi.b\t#$1D,1(a0)')
            self.emit('\tbne.s\t.eu_nx')
            self.emit('\tmove.b\t3(a0),d0')
            self.emit('\tlsl.w\t#8,d0')
            self.emit('\tmove.b\t4(a0),d0')
            self.emit('\tsubq.w\t#8,d0')
            self.emit('\tmove.b\td0,4(a0)')
            self.emit('\tlsr.w\t#8,d0')
            self.emit('\tmove.b\td0,3(a0)')
            self.emit('\tbra.s\t.eu_nx')
            return
        if self.which == 'sub' and a == 0xC825:
            # Bit-exact fast-path for sub terrain_at ($C825..$C877): preserves X (d3), sets A=$FF or $00 + N/Z/V
            self.emit('\tmoveq\t#0,d0')
            self.emit('\tmove.b\t$61(a4),d0')
            self.emit('\tbmi.s\t.ta_sol')
            self.emit('\tmoveq\t#0,d1')
            self.emit('\tmove.b\t$7F(a4),d1')
            self.emit('\tcmp.b\t.ta_lim(pc,d1.w),d0')
            self.emit('\tbcc.s\t.ta_sol')
            self.emit('\tbtst\t#3,$63(a4)')
            self.emit('\tbne.s\t.ta_sol')
            self.emit('\tmoveq\t#0,d1')
            self.emit('\tbtst\t#0,$3F(a4)')
            self.emit('\tbeq.s\t.ta_hor')
            self.emit('\tmove.b\t$63(a4),d1')
            self.emit('\tlsl.w\t#3,d1')
            self.emit('\tadd.b\td0,d1')
            self.emit('\tbra.s\t.ta_idx')
            self.emit('.ta_hor:')
            self.emit('\tmove.b\td0,d1')
            self.emit('\tlsl.w\t#3,d1')
            self.emit('\tadd.b\t$63(a4),d1')
            self.emit('.ta_idx:')
            self.emit('\tlsl.w\t#5,d1')
            self.emit('\tmoveq\t#0,d2')
            self.emit('\tmove.b\t$62(a4),d2')
            self.emit('\tandi.b\t#$F0,d2')
            self.emit('\tlsr.b\t#3,d2')
            self.emit('\tmove.b\t$64(a4),d0')
            self.emit('\tbpl.s\t.ta_ni')
            self.emit('\taddq.b\t#1,d2')
            self.emit('.ta_ni:')
            self.emit('\tadd.w\td2,d1')
            self.emit('\taddi.w\t#$0800,d1')
            self.emit('\tmove.b\t(a4,d1.w),d1')
            self.emit('\tlsr.b\t#4,d0')
            self.emit('\tnot.b\td0')
            self.emit('\tandi.w\t#7,d0')
            self.emit('\tbtst\td0,d1')
            self.emit('\tbne.s\t.ta_sol')
            self.emit('\tmoveq\t#0,d0')
            self.emit('\trts')
            self.emit('.ta_sol:')
            self.emit('\tmoveq\t#-1,d0')
            self.emit('\trts')
            self.emit('\tcnop\t0,2')
            self.emit('.ta_lim:\tdc.b\t2,1,2,1,2,8,8,8')
            return
        if self.which == 'sub' and a == 0xC891:
            # Bit-exact fast-path for sub enemy_shots_update ($C891..$C8E5): 12 slots at $01AA, stride 25
            self.emit('\tsubq.w\t#7,d5')
            self.emit('\tmove.w\t#$01AA,d3')
            self.emit('.esu_lp:')
            self.emit('\tmove.b\t(a4,d3.w),d0')
            self.emit('\tbpl.s\t.esu_nx')
            self.emit('\tbtst\t#6,d0')
            self.emit('\tbeq.s\t.esu_go')
            self.emit('\taddq.b\t#1,20(a4,d3.w)')
            self.emit('\tmove.b\t20(a4,d3.w),d0')
            self.emit('\tcmpi.b\t#$0A,1(a4,d3.w)')
            self.emit('\tbeq.s\t.esu_ta')
            self.emit('\tcmpi.b\t#$14,d0')
            self.emit('\tbcs.s\t.esu_d1')
            self.emit('.esu_cl:')
            self.emit('\tclr.b\t(a4,d3.w)')
            self.emit('\tbra.s\t.esu_nx')
            self.emit('.esu_ta:')
            self.emit('\tcmpi.b\t#1,d0')
            self.emit('\tbne.s\t.esu_t2')
            self.emit('\tmove.b\t#$1C,$13(a4)')
            self.emit('\tjsr\t_oscar_main_irq')
            self.emit('\tmove.b\t20(a4,d3.w),d0')
            self.emit('.esu_t2:')
            self.emit('\tcmpi.b\t#$2C,d0')
            self.emit('\tbcc.s\t.esu_cl')
            self.emit('.esu_go:')
            self.emit('\tmoveq\t#0,d2')
            self.emit('\tmove.b\t1(a4,d3.w),d2')
            self.emit('\tlsl.w\t#2,d2')
            self.emit('\tlea\ts_jtab_C8E6,a0')
            self.emit('\tmove.l\t(a0,d2.w),a0')
            self.emit('\tjsr\t(a0)')
            self.emit('.esu_nx:')
            self.emit('\taddi.w\t#25,d3')
            self.emit('\tcmpi.w\t#$02D6,d3')
            self.emit('\tbne.s\t.esu_lp')
            self.emit('\taddq.w\t#7,d5')
            self.emit('\trts')
            self.emit('.esu_d1:')
            self.emit('\tcmpi.b\t#2,d0')
            self.emit('\tbne.s\t.esu_d2')
            self.emit('\tmove.b\t#$15,$13(a4)')
            self.emit('\tjsr\t_oscar_main_irq')
            self.emit('.esu_d2:')
            self.emit('\tbsr\ts_CF46')
            self.emit('\tbra.s\t.esu_nx')
            return
        if self.which == 'sub' and a == 0xC912:
            # Bit-exact fast-path for sub enemy shot 24-bit velocity step ($C912..$C92C)
            self.emit('\tlea\t(a4,d3.w),a0')
            self.emit('\tmove.b\t12(a0),d0')
            self.emit('\tmove.b\t13(a0),d1')
            self.emit('\tmove.b\t3(a0),d6')
            self.emit('\tadd.b\t4(a0),d1')
            self.emit('\taddx.b\td6,d0')
            self.emit('\tmove.b\td0,3(a0)')
            self.emit('\tmove.b\td1,4(a0)')
            self.emit('\tmove.b\t12(a0),d2')
            self.emit('\tsmi\td0')
            self.emit('\tmove.b\t2(a0),d6')
            self.emit('\taddx.b\td6,d0')
            self.emit('\tmove.b\td0,2(a0)')
            self.emit('\tmove.b\t14(a0),d0')
            self.emit('\tmove.b\t15(a0),d1')
            self.emit('\tmove.b\t6(a0),d6')
            self.emit('\tadd.b\t7(a0),d1')
            self.emit('\taddx.b\td6,d0')
            self.emit('\tmove.b\td0,6(a0)')
            self.emit('\tmove.b\td1,7(a0)')
            self.emit('\tmove.b\t14(a0),d2')
            self.emit('\tsmi\td0')
            self.emit('\tmove.b\t5(a0),d6')
            self.emit('\taddx.b\td6,d0')
            self.emit('\tmove.b\td0,5(a0)')
            self.emit('\trts')
            return
        if self.which == 'sub' and a == 0xCF46:
            # Bit-exact fast-path for sub enemy shot world->screen coords ($CF46..$CF54)
            self.emit('\tlea\t(a4,d3.w),a0')
            self.emit('\tmove.w\t$84(a4),d0')
            self.emit('\taddi.w\t#$0100,d0')
            self.emit('\tmove.b\t2(a0),d1')
            self.emit('\tlsl.w\t#8,d1')
            self.emit('\tmove.b\t3(a0),d1')
            self.emit('\tsub.w\td1,d0')
            self.emit('\tmove.b\td0,9(a0)')
            self.emit('\tlsr.w\t#8,d0')
            self.emit('\tmove.b\td0,8(a0)')
            self.emit('\tmove.b\t$87(a4),d0')
            self.emit('\taddq.b\t#1,d0')
            self.emit('\tlsl.w\t#8,d0')
            self.emit('\tmove.b\t$88(a4),d0')
            self.emit('\tmove.b\t5(a0),d1')
            self.emit('\tlsl.w\t#8,d1')
            self.emit('\tmove.b\t6(a0),d1')
            self.emit('\tsub.w\td1,d0')
            self.emit('\tmove.b\td0,11(a0)')
            self.emit('\tlsr.w\t#8,d0')
            self.emit('\tmove.b\td0,10(a0)')
            self.emit('\trts')
            return
        if self.which == 'sub' and a == 0xCF55:
            # Bit-exact fast-path for sub enemy shot bounds + terrain collision ($CF55..$CF9B)
            self.emit('\tlea\t(a4,d3.w),a0')
            self.emit('\tmove.b\t10(a0),d0')
            self.emit('\tlsl.w\t#8,d0')
            self.emit('\tmove.b\t11(a0),d0')
            self.emit('\tsubi.w\t#$0080,d0')
            self.emit('\tbcc.s\t.eb_x')
            self.emit('\tneg.w\td0')
            self.emit('.eb_x:')
            self.emit('\tcmpi.w\t#$0090,d0')
            self.emit('\tbcc.s\t.eb_cl')
            self.emit('\tmove.b\t8(a0),d0')
            self.emit('\tlsl.w\t#8,d0')
            self.emit('\tmove.b\t9(a0),d0')
            self.emit('\tsubi.w\t#$0080,d0')
            self.emit('\tbcc.s\t.eb_y')
            self.emit('\tneg.w\td0')
            self.emit('.eb_y:')
            self.emit('\tcmpi.w\t#$0090,d0')
            self.emit('\tbcc.s\t.eb_cl')
            self.emit('\tbtst\t#5,(a0)')
            self.emit('\tbne.s\t.eb_ok')
            self.emit('\tmove.b\t5(a0),$63(a4)')
            self.emit('\tmove.b\t6(a0),$64(a4)')
            self.emit('\tmove.b\t2(a0),$61(a4)')
            self.emit('\tmove.b\t3(a0),$62(a4)')
            self.emit('\tjsr\ts_C825')
            self.emit('\ttst.b\td0')
            self.emit('\tbpl.s\t.eb_ok')
            self.emit('\tori.b\t#$40,(a4,d3.w)')
            self.emit('\tclr.b\t20(a4,d3.w)')
            self.emit('\trts')
            self.emit('.eb_cl:')
            self.emit('\tclr.b\t(a0)')
            self.emit('.eb_ok:')
            self.emit('\trts')
            return
        if self.which == 'sub' and a == 0xCFF8:
            # Bit-exact fast-path for sub lifts_update ($CFF8..$D12D): 3..11 slots at $04D4, stride 19 (odd-safe!)
            # Preserves d5 (U); writes 0 to -1(a4,d5.w) if loop executes.
            self.emit('\ttst.b\t$7B(a4)')
            self.emit('\tbmi.w\t.lf_rt')
            self.emit('\tmoveq\t#0,d2')
            self.emit('\tmove.b\t$7F(a4),d2')
            self.emit('\tsubq.b\t#4,d2')
            self.emit('\tbcs.w\t.lf_rt')
            self.emit('\tmoveq\t#0,d7')
            self.emit('\tlea\t.lf_cnt(pc),a0')
            self.emit('\tmove.b\t(a0,d2.w),d7')
            self.emit('\tsubq.w\t#1,d7')
            # Hoist scroll_y+$80 -> d3.w, scroll_x+$80 -> d4.w (save/restore? Caller 406D doesn't read X/Y, but keep d2=stage-4 in high word of d7!)
            self.emit('\tswap\td7')
            self.emit('\tmove.w\td2,d7')       # d7.w = stage-4 (0..3), high word = loop count - 1
            self.emit('\tswap\td7')
            self.emit('\tmove.w\t$84(a4),d3')
            self.emit('\taddi.w\t#$0080,d3')   # d3.w = scroll_y + $80
            self.emit('\tmove.b\t$87(a4),d4')
            self.emit('\tlsl.w\t#8,d4')
            self.emit('\tmove.b\t$88(a4),d4')
            self.emit('\taddi.w\t#$0080,d4')   # d4.w = scroll_x + $80
            self.emit('\tlea\t$04D4(a4),a0')
            self.emit('.lf_lp:')
            self.emit('\ttst.b\t(a0)')
            self.emit('\tbpl.w\t.lf_nx')
            # Range check ($D0D3) using hoisted stage-4 in high word of d7
            self.emit('\tswap\td7')
            self.emit('\ttst.w\td7')
            self.emit('\tbeq.s\t.lf_r0')       # Stage 5: abs((sx+$80)-x) < $90
            self.emit('\tcmpi.w\t#1,d7')
            self.emit('\tbeq.s\t.lf_r1')       # Stage 6: sy >= $0470
            self.emit('\tcmpi.w\t#2,d7')
            self.emit('\tbeq.s\t.lf_r2')       # Stage 7: abs((sy+$80)-y) < $0160
            # Stage 8+: abs((sy+$80)-y) < $01A0
            self.emit('\tswap\td7')
            self.emit('\tmove.w\td3,d0')
            self.emit('\tmove.b\t1(a0),d1')
            self.emit('\tlsl.w\t#8,d1')
            self.emit('\tmove.b\t2(a0),d1')
            self.emit('\tsub.w\td1,d0')
            self.emit('\tbcc.s\t.lf_p3')
            self.emit('\tneg.w\td0')
            self.emit('.lf_p3:')
            self.emit('\tcmpi.w\t#$01A0,d0')
            self.emit('\tblo.s\t.lf_in')
            self.emit('\tbra.s\t.lf_out')
            self.emit('.lf_r0:')
            self.emit('\tswap\td7')
            self.emit('\tmove.w\td4,d0')
            self.emit('\tmove.b\t4(a0),d1')
            self.emit('\tlsl.w\t#8,d1')
            self.emit('\tmove.b\t5(a0),d1')
            self.emit('\tsub.w\td1,d0')
            self.emit('\tbcc.s\t.lf_p0')
            self.emit('\tneg.w\td0')
            self.emit('.lf_p0:')
            self.emit('\tcmpi.w\t#$0090,d0')
            self.emit('\tblo.s\t.lf_in')
            self.emit('\tbra.s\t.lf_out')
            self.emit('.lf_r1:')
            self.emit('\tswap\td7')
            self.emit('\tcmpi.w\t#$0470,$84(a4)')
            self.emit('\tbhs.s\t.lf_in')
            self.emit('\tbra.s\t.lf_out')
            self.emit('.lf_r2:')
            self.emit('\tswap\td7')
            self.emit('\tmove.w\td3,d0')
            self.emit('\tmove.b\t1(a0),d1')
            self.emit('\tlsl.w\t#8,d1')
            self.emit('\tmove.b\t2(a0),d1')
            self.emit('\tsub.w\td1,d0')
            self.emit('\tbcc.s\t.lf_p2')
            self.emit('\tneg.w\td0')
            self.emit('.lf_p2:')
            self.emit('\tcmpi.w\t#$0160,d0')
            self.emit('\tblo.s\t.lf_in')
            self.emit('.lf_out:')
            self.emit('\tandi.b\t#$BF,(a0)')
            self.emit('\tbra.w\t.lf_nx')
            # In range: set bit 6, update Y 24-bit, optional X 24-bit
            self.emit('.lf_in:')
            self.emit('\tori.b\t#$40,(a0)')
            self.emit('\tmove.b\t11(a0),d0')
            self.emit('\tmove.b\t12(a0),d1')
            self.emit('\tmove.b\t2(a0),d6')
            self.emit('\tadd.b\t3(a0),d1')
            self.emit('\taddx.b\td6,d0')
            self.emit('\tmove.b\td0,2(a0)')
            self.emit('\tmove.b\td1,3(a0)')
            self.emit('\tmove.b\t11(a0),d2')
            self.emit('\tsmi\td0')
            self.emit('\tmove.b\t1(a0),d6')
            self.emit('\taddx.b\td6,d0')
            self.emit('\tmove.b\td0,1(a0)')
            # X 24-bit update if [13,14] != 0
            self.emit('\tmove.b\t13(a0),d0')
            self.emit('\tmove.b\t14(a0),d1')
            self.emit('\tmove.b\td0,d2')
            self.emit('\tor.b\td1,d2')
            self.emit('\tbeq.s\t.lf_vis')
            self.emit('\tmove.b\t5(a0),d6')
            self.emit('\tadd.b\t6(a0),d1')
            self.emit('\taddx.b\td6,d0')
            self.emit('\tmove.b\td0,5(a0)')
            self.emit('\tmove.b\td1,6(a0)')
            self.emit('\tmove.b\t13(a0),d2')
            self.emit('\tsmi\td0')
            self.emit('\tmove.b\t4(a0),d6')
            self.emit('\taddx.b\td6,d0')
            self.emit('\tmove.b\td0,4(a0)')
            # Visibility check: abs((sy+$80)-y) < $90 && abs((sx+$80)-x) < $90
            self.emit('.lf_vis:')
            self.emit('\tmove.w\td3,d0')
            self.emit('\tmove.b\t1(a0),d1')
            self.emit('\tlsl.w\t#8,d1')
            self.emit('\tmove.b\t2(a0),d1')
            self.emit('\tsub.w\td1,d0')
            self.emit('\tbcc.s\t.lf_vy')
            self.emit('\tneg.w\td0')
            self.emit('.lf_vy:')
            self.emit('\tcmpi.w\t#$0090,d0')
            self.emit('\tbhs.s\t.lf_nv')
            self.emit('\tmove.w\td4,d0')
            self.emit('\tmove.b\t4(a0),d6')
            self.emit('\tlsl.w\t#8,d6')
            self.emit('\tmove.b\t5(a0),d6')
            self.emit('\tsub.w\td6,d0')
            self.emit('\tbcc.s\t.lf_vx')
            self.emit('\tneg.w\td0')
            self.emit('.lf_vx:')
            self.emit('\tcmpi.w\t#$0090,d0')
            self.emit('\tbhs.s\t.lf_nv')
            # Visible: set bit 5, compute screen Y/X and bit 4 (above Oscar blink)
            self.emit('\tori.b\t#$20,(a0)')
            self.emit('\tmove.w\td3,d0')
            self.emit('\taddi.w\t#$0080,d0')   # scroll_y + $0100
            self.emit('\tsub.w\td1,d0')        # d1 still = lift_y!
            self.emit('\tandi.w\t#$01FF,d0')
            self.emit('\tmove.b\td0,8(a0)')
            self.emit('\tmove.w\td0,d1')
            self.emit('\tlsr.w\t#8,d1')
            self.emit('\tmove.b\td1,7(a0)')
            self.emit('\taddi.w\t#$0014,d0')
            self.emit('\tandi.w\t#$01FF,d0')
            self.emit('\tbtst\t#8,d0')
            self.emit('\tbne.s\t.lf_c10')
            self.emit('\tcmp.b\t$57(a4),d0')
            self.emit('\tbhs.s\t.lf_c10')
            self.emit('\tori.b\t#$10,(a0)')
            self.emit('\tbra.s\t.lf_sx')
            self.emit('.lf_c10:')
            self.emit('\tandi.b\t#$EF,(a0)')
            self.emit('.lf_sx:')
            self.emit('\tmove.w\td4,d0')
            self.emit('\taddi.w\t#$0080,d0')   # scroll_x + $0100
            self.emit('\tsub.w\td6,d0')        # d6 still = lift_x!
            self.emit('\tandi.w\t#$01FF,d0')
            self.emit('\tmove.b\td0,10(a0)')
            self.emit('\tlsr.w\t#8,d0')
            self.emit('\tmove.b\td0,9(a0)')
            self.emit('\tbra.s\t.lf_tm')
            self.emit('.lf_nv:')
            self.emit('\tandi.b\t#$DF,(a0)')
            # Turnaround timer [17,18] += 1; if >= [15,16] reset & negate [11,12]
            self.emit('.lf_tm:')
            self.emit('\tmove.b\t17(a0),d0')
            self.emit('\tlsl.w\t#8,d0')
            self.emit('\tmove.b\t18(a0),d0')
            self.emit('\taddq.w\t#1,d0')
            self.emit('\tmove.b\td0,18(a0)')
            self.emit('\tmove.w\td0,d1')
            self.emit('\tlsr.w\t#8,d1')
            self.emit('\tmove.b\td1,17(a0)')
            self.emit('\tmove.b\t15(a0),d1')
            self.emit('\tlsl.w\t#8,d1')
            self.emit('\tmove.b\t16(a0),d1')
            self.emit('\tcmp.w\td1,d0')
            self.emit('\tblo.s\t.lf_nx')
            self.emit('\tclr.b\t17(a0)')
            self.emit('\tclr.b\t18(a0)')
            self.emit('\tmove.b\t11(a0),d0')
            self.emit('\tlsl.w\t#8,d0')
            self.emit('\tmove.b\t12(a0),d0')
            self.emit('\tneg.w\td0')
            self.emit('\tmove.b\td0,12(a0)')
            self.emit('\tlsr.w\t#8,d0')
            self.emit('\tmove.b\td0,11(a0)')
            self.emit('.lf_nx:')
            self.emit('\tlea\t19(a0),a0')
            self.emit('\tdbra\td7,.lf_lp')
            self.emit('\tclr.b\t-1(a4,d5.w)')
            self.emit('.lf_rt:')
            self.emit('\trts')
            self.emit('.lf_cnt:\tdc.b\t3,4,11,10')
            self.emit('\tcnop\t0,2')
            return
        if self.which == 'sub' and a == 0xD132:
            # Bit-exact fast-path for sub shots_hit_enemies ($D132..$D1AE)
            self.emit('\tmove.b\t$7B(a4),d0')
            self.emit('\tandi.b\t#$C0,d0')
            self.emit('\tbne\ts_D31C')
            self.emit('\tsubq.w\t#3,d5')
            self.emit('\tmove.w\t#$00EA,d3')
            return
        if self.which == 'sub' and a == 0xD13F:
            self.emit('\tmove.b\t(a4,d3.w),d0')
            self.emit('\tbpl\ts_she_nx_sh')
            self.emit('\tbtst\t#6,d0')
            self.emit('\tbeq.s\t.she_ok')
            self.emit('\tcmpi.b\t#$02,1(a4,d3.w)')
            self.emit('\tbne\ts_she_nx_sh')
            self.emit('\tmove.b\t$1C(a4),d0')
            self.emit('\tandi.b\t#$03,d0')
            self.emit('\tbne\ts_she_nx_sh')
            self.emit('.she_ok:')
            self.emit('\tmove.b\t8(a4,d3.w),d0')
            self.emit('\tor.b\t10(a4,d3.w),d0')
            self.emit('\tbne\ts_she_nx_sh')
            self.emit('\tmove.w\t#$02D6,d4')
            return
        if self.which == 'sub' and a == 0xD164:
            assert self._rom_contiguous(0xD31D, 0xD3A0)
            pofs = self._rom_packed_ofs(0xD31D)
            self.emit(f'\tlea\t${pofs:04X}(a5),a1')
            self.emit('\tmove.b\t9(a4,d3.w),d6')
            self.emit('\tmove.b\t11(a4,d3.w),d7')
            self.emit('.she_en:')
            self.emit('\tmove.b\t(a4,d4.w),d0')
            self.emit('\tbpl.s\t.she_nx_en')
            self.emit('\tandi.b\t#$4C,d0')
            self.emit('\tbne.s\t.she_nx_en')
            self.emit('\tmove.b\t9(a4,d4.w),d0')
            self.emit('\tor.b\t11(a4,d4.w),d0')
            self.emit('\tbne.s\t.she_nx_en')
            self.emit('\tmoveq\t#0,d2')
            self.emit('\tmove.b\t1(a4,d4.w),d2')
            self.emit('\tmove.b\t10(a4,d4.w),d0')
            self.emit('\tcmpi.b\t#$21,d2')
            self.emit('\tbne.s\t.she_n21')
            self.emit('\taddi.b\t#$10,d0')
            self.emit('.she_n21:')
            self.emit('\tsub.b\td6,d0')
            self.emit('\tbcc.s\t.she_py')
            self.emit('\tneg.b\td0')
            self.emit('.she_py:')
            self.emit('\tadd.w\td2,d2')
            self.emit('\tcmp.b\t(a1,d2.w),d0')
            self.emit('\tbcc.s\t.she_nx_en')
            self.emit('\tmove.b\t12(a4,d4.w),d0')
            self.emit('\tsub.b\td7,d0')
            self.emit('\tbcc.s\t.she_px')
            self.emit('\tneg.b\td0')
            self.emit('.she_px:')
            self.emit('\tcmp.b\t1(a1,d2.w),d0')
            self.emit('\tbcc.s\t.she_nx_en')
            self.emit('\tbra.s\ts_D1B2')
            self.emit('.she_nx_en:')
            self.emit('\taddi.w\t#30,d4')
            self.emit('\tcmpi.w\t#$04D4,d4')
            self.emit('\tbne.s\t.she_en')
            self.emit('s_she_nx_sh:')
            self.emit('\taddi.w\t#24,d3')
            self.emit('\tcmpi.w\t#$01AA,d3')
            self.emit('\tbne\ts_D13F')
            self.emit('\taddq.w\t#3,d5')
            self.emit('\trts')
            return
        if self.which == 'sub' and a == 0xD3CD:
            # Bit-exact fast-path for sub sparks_update ($D3CD..$D436): 20 slots at $05D2, stride 16
            self.emit('\tlea\t$05D2(a4),a0')
            self.emit('\tmoveq\t#19,d7')
            self.emit('.sp_lp:')
            self.emit('\ttst.b\t(a0)')
            self.emit('\tbpl\t.sp_nx')
            self.emit('\taddq.b\t#1,15(a0)')
            # Y 24-bit fixed-point update: [1,2,3] += signext16([11,12])
            self.emit('\tmove.b\t11(a0),d0')
            self.emit('\tmove.b\t12(a0),d1')
            self.emit('\tmove.b\t2(a0),d6')
            self.emit('\tadd.b\t3(a0),d1')
            self.emit('\taddx.b\td6,d0')
            self.emit('\tmove.b\td0,2(a0)')
            self.emit('\tmove.b\td1,3(a0)')
            self.emit('\tmove.b\t11(a0),d2')
            self.emit('\tsmi\td0')
            self.emit('\tmove.b\t1(a0),d6')
            self.emit('\taddx.b\td6,d0')
            self.emit('\tmove.b\td0,1(a0)')
            # X 24-bit fixed-point update: [4,5,6] += signext16([13,14])
            self.emit('\tmove.b\t13(a0),d0')
            self.emit('\tmove.b\t14(a0),d1')
            self.emit('\tmove.b\t5(a0),d6')
            self.emit('\tadd.b\t6(a0),d1')
            self.emit('\taddx.b\td6,d0')
            self.emit('\tmove.b\td0,5(a0)')
            self.emit('\tmove.b\td1,6(a0)')
            self.emit('\tmove.b\t13(a0),d2')
            self.emit('\tsmi\td0')
            self.emit('\tmove.b\t4(a0),d6')
            self.emit('\taddx.b\td6,d0')
            self.emit('\tmove.b\td0,4(a0)')
            # Screen-relative Y = (($84 + $0100) - [1,2]) & $01FF -> [7,8]
            self.emit('\tmove.b\t$84(a4),d0')
            self.emit('\taddq.b\t#1,d0')
            self.emit('\tmove.b\t$85(a4),d1')
            self.emit('\tmove.b\t1(a0),d6')
            self.emit('\tsub.b\t2(a0),d1')
            self.emit('\tsubx.b\td6,d0')
            self.emit('\tandi.b\t#$01,d0')
            self.emit('\tmove.b\td0,7(a0)')
            self.emit('\tmove.b\td1,8(a0)')
            self.emit('\tmove.b\td0,d2')
            # Screen-relative X = (($87 + $0100) - [4,5]) & $01FF -> [9,10]
            self.emit('\tmove.b\t$87(a4),d0')
            self.emit('\taddq.b\t#1,d0')
            self.emit('\tmove.b\t$88(a4),d1')
            self.emit('\tmove.b\t4(a0),d6')
            self.emit('\tsub.b\t5(a0),d1')
            self.emit('\tsubx.b\td6,d0')
            self.emit('\tandi.b\t#$01,d0')
            self.emit('\tmove.b\td0,9(a0)')
            self.emit('\tmove.b\td1,10(a0)')
            self.emit('\tor.b\td0,d2')
            self.emit('\tbeq.s\t.sp_on')
            self.emit('\tclr.b\t(a0)')
            self.emit('\tbra.s\t.sp_nx')
            self.emit('.sp_on:')
            self.emit('\tcmpi.b\t#$08,15(a0)')
            self.emit('\tbcs.s\t.sp_nx')
            # v += (v >> 3) for vy [11,12] and vx [13,14]
            self.emit('\tmove.b\t11(a0),d0')
            self.emit('\trol.w\t#8,d0')
            self.emit('\tmove.b\t12(a0),d0')
            self.emit('\tmove.w\td0,d2')
            self.emit('\tasr.w\t#3,d2')
            self.emit('\tadd.w\td2,d0')
            self.emit('\tmove.b\td0,12(a0)')
            self.emit('\tror.w\t#8,d0')
            self.emit('\tmove.b\td0,11(a0)')
            self.emit('\tmove.b\t13(a0),d0')
            self.emit('\trol.w\t#8,d0')
            self.emit('\tmove.b\t14(a0),d0')
            self.emit('\tmove.w\td0,d2')
            self.emit('\tasr.w\t#3,d2')
            self.emit('\tadd.w\td2,d0')
            self.emit('\tmove.b\td0,14(a0)')
            self.emit('\tror.w\t#8,d0')
            self.emit('\tmove.b\td0,13(a0)')
            self.emit('.sp_nx:')
            self.emit('\tlea\t16(a0),a0')
            self.emit('\tdbra\td7,.sp_lp')
            self.emit('\tmove.w\t#$0712,d3')
            self.emit('\trts')
            return
        if a in self.fused_shift:
            op68, reg, cnt = self.fused_shift[a]
            self.emit(f'\t{op68}\t#{cnt},{reg}')
            return
        if a in self.mul32_addrs:
            # Fused LDA #$20; MUL (B * 32 -> A = B >> 3, B = B << 5, no live flags)
            self.emit('\tmove.b\td1,d0')
            self.emit('\tlsr.b\t#3,d0')
            self.emit('\tlsl.b\t#5,d1')
            return

        kind, val = parse_arg(arg)

        # ---- Branches ----
        BR_MAP = {
            'BRA': 'jmp', 'LBRA': 'jmp',
            'BRN': None, 'LBRN': None,
            'BEQ': 'beq', 'LBEQ': 'beq', 'BNE': 'bne', 'LBNE': 'bne',
            'BMI': 'bmi', 'LBMI': 'bmi', 'BPL': 'bpl', 'LBPL': 'bpl',
            'BVS': 'bvs', 'LBVS': 'bvs', 'BVC': 'bvc', 'LBVC': 'bvc',
            'BCC': 'bcc', 'LBCC': 'bcc', 'BCS': 'bcs', 'LBCS': 'bcs',
            'BHI': 'bhi', 'LBHI': 'bhi', 'BLS': 'bls', 'LBLS': 'bls',
            'BGE': 'bge', 'LBGE': 'bge', 'BLT': 'blt', 'LBLT': 'blt',
            'BGT': 'bgt', 'LBGT': 'bgt', 'BLE': 'ble', 'LBLE': 'ble',
        }
        INV_CC = {
            'beq': 'bne', 'bne': 'beq',
            'bmi': 'bpl', 'bpl': 'bmi',
            'bvs': 'bvc', 'bvc': 'bvs',
            'bcc': 'bcs', 'bcs': 'bcc',
            'bhi': 'bls', 'bls': 'bhi',
            'bge': 'blt', 'blt': 'bge',
            'bgt': 'ble', 'ble': 'bgt',
        }
        if mn in BR_MAP:
            m68 = BR_MAP[mn]
            if m68 is None:
                return
            t = tg[0]
            if m68 in INV_CC and abs(t - a) >= 0x2000:
                self.emit(f'\t{INV_CC[m68]}.s\t.lbr_{a:04X}')
                self.emit(f'\tjmp\t{self.lbl(t)}')
                self.emit(f'.lbr_{a:04X}:')
            else:
                self.emit(f'\t{m68}\t{self.lbl(t)}')
            return
        if mn in ('BSR', 'LBSR'):
            # vasm -opt-allbra shrinks in-range jsr to PC-relative bsr without warnings
            self.emit(f'\tjsr\t{self.lbl(tg[0])}')
            return
        if mn == 'RTS':
            self.emit('\trts')
            return
        if mn == 'RTI':
            self.emit('\trts')
            return
        if mn == 'NOP':
            return
        if mn in ('ORCC', 'ANDCC'):
            # Only used for IRQ mask ($FF / $EF) at boot
            return

        # ---- Direct / Indirect JMP & JSR ----
        if mn in ('JMP', 'JSR'):
            op68 = 'jmp' if mn == 'JMP' else 'jsr'
            if kind == 'ext':
                # vasm -opt-allbra shrinks in-range jmp/jsr to PC-relative bra/bsr (2-4B, no reloc)
                # and keeps >32KB targets as absolute jmp/jsr without warning 2047
                self.emit(f'\t{op68}\t{self.lbl(val)}')
                return
            # Indirect jump table dispatch!
            assert a in self.site_tables, f'{self.which} {a:04X}: unhandled indirect {text}'
            mode, tab_addr, reg_or_off, acc = self.site_tables[a]
            jlab = f'{self.pfx}_jtab_{tab_addr:04X}'
            if mode == 'single':
                # acc is 'A' or 'B' holding 2 * index (signed byte on 6809)
                areg = 'd0' if acc == 'A' else 'd1'
                self.emit(f'\tmove.b\t{areg},d2')
                self.emit('\text.w\td2')
                self.emit('\tadd.w\td2,d2')
                self.emit(f'\tlea\t{jlab},a0')
                self.emit('\tmove.l\t(a0,d2.w),a0')
                self.emit(f'\t{op68}\t(a0)')
                return
            if mode == 'dual':
                # Y/X holds either tab_addr (T1) or T2; offset = (reg - tab_addr) + signext(acc)
                areg = 'd0' if acc == 'A' else 'd1'
                rreg = REG16_MAP[reg_or_off]
                self.emit(f'\tmove.b\t{areg},d2')
                self.emit('\text.w\td2')
                self.emit(f'\tadd.w\t{rreg},d2')
                self.emit(f'\tsub.w\t#${tab_addr:04X},d2')
                self.emit('\tadd.w\td2,d2')
                self.emit(f'\tlea\t{jlab},a0')
                self.emit('\tmove.l\t(a0,d2.w),a0')
                self.emit(f'\t{op68}\t(a0)')
                return
            if mode == 'u1_y':
                # JSR [1,U] in main: index is byte at reg_or_off(Y) (in RAM!)
                yoff = reg_or_off
                self.emit('\tmoveq\t#0,d2')
                self.emit(f'\tmove.b\t{yoff}(a4,d4.w),d2')
                self.emit('\tlsl.w\t#2,d2')
                self.emit(f'\tlea\t{jlab},a0')
                self.emit('\tmove.l\t(a0,d2.w),a0')
                self.emit(f'\t{op68}\t(a0)')
                return

        # ---- 8-bit Loads & Stores (preserve C/X on 6809; 68000 move.b/moveq preserves X, clears C!) ----
        if mn in ('LDA', 'LDB'):
            reg = 'd0' if mn == 'LDA' else 'd1'
            save_c = need_c
            if save_c: self.emit('\tmove.w\tsr,d7')
            if kind == 'imm':
                sval = val - 256 if val >= 128 else val
                self.emit(f'\tmoveq\t#{sval},{reg}')
            elif kind == 'ext' and 0x3C00 <= val < 0x4000:
                self._emit_hw_read8(val, reg)
            else:
                ea = self._ea_to_a0(kind, val, is_write=False)
                self.emit(f'\tmove.b\t{ea or "(a0)"},{reg}')
            if save_c:
                self._restore_c(need_nzv)
            return

        if mn in ('STA', 'STB'):
            reg = 'd0' if mn == 'STA' else 'd1'
            save_c = need_c
            if save_c: self._save_cx()
            if kind == 'ext' and 0x3C00 <= val < 0x4000:
                self._emit_hw_write8(val, reg)
                if need_nzv: self.emit(f'\ttst.b\t{reg}')
            else:
                ea = self._ea_to_a0(kind, val, is_write=True)
                self.emit(f'\tmove.b\t{reg},{ea or "(a0)"}')
            if save_c:
                self._restore_c(need_nzv)
            return

        # ---- 16-bit Loads & Stores ----
        if mn == 'LDD':
            save_c = need_c
            if save_c: self.emit('\tmove.w\tsr,d7')
            nz_only = live_after & {'N', 'Z', 'V'}
            if kind == 'imm':
                hi = (val >> 8) & 0xFF
                lo = val & 0xFF
                shi = hi - 256 if hi >= 128 else hi
                slo = lo - 256 if lo >= 128 else lo
                self.emit(f'\tmoveq\t#{shi},d0')
                self.emit(f'\tmoveq\t#{slo},d1')
                if nz_only:
                    if nz_only == {'N'}:
                        self.emit('\ttst.b\td0')
                    elif nz_only == {'Z'}:
                        self.emit('\tmove.b\td0,d2')
                        self.emit('\tor.b\td1,d2')
                    else:
                        self.emit(f'\tmove.w\t#${val:04X},d2')
                        self.emit('\ttst.w\td2')
            else:
                ea = self._ea_to_a0(kind, val, is_write=False, is_word=True)
                if ea is not None:
                    ea_hi, ea_lo = self._offset_ea_pair(ea)
                    if nz_only == {'N'}:
                        # Load low byte first, then high byte sets exact N flag for free!
                        self.emit(f'\tmove.b\t{ea_lo},d1')
                        self.emit(f'\tmove.b\t{ea_hi},d0')
                    else:
                        self.emit(f'\tmove.b\t{ea_hi},d0')
                        self.emit(f'\tmove.b\t{ea_lo},d1')
                else:
                    if nz_only == {'N'}:
                        self.emit('\tmove.b\t1(a0),d1')
                        self.emit('\tmove.b\t(a0),d0')
                    else:
                        self.emit('\tmove.b\t(a0),d0')
                        self.emit('\tmove.b\t1(a0),d1')
                if nz_only and nz_only != {'N'}:
                    if nz_only == {'Z'}:
                        self.emit('\tmove.b\td0,d2')
                        self.emit('\tor.b\td1,d2')
                    else:
                        self.emit('\tmove.b\td0,d2')
                        self.emit('\trol.w\t#8,d2')
                        self.emit('\tmove.b\td1,d2')
                        self.emit('\ttst.w\td2')
            if save_c:
                self._restore_c(need_nzv)
            return

        if mn == 'STD':
            save_c = need_c
            if save_c: self.emit('\tmove.w\tsr,d7')
            nz_only = live_after & {'N', 'Z', 'V'}
            if kind == 'ext' and 0x3C00 <= val < 0x4000:
                self._emit_hw_write16_d(val)
            else:
                ea = self._ea_to_a0(kind, val, is_write=True, is_word=True)
                if ea is not None:
                    ea_hi, ea_lo = self._offset_ea_pair(ea)
                    if nz_only == {'N'}:
                        self.emit(f'\tmove.b\td1,{ea_lo}')
                        self.emit(f'\tmove.b\td0,{ea_hi}')
                    else:
                        self.emit(f'\tmove.b\td0,{ea_hi}')
                        self.emit(f'\tmove.b\td1,{ea_lo}')
                else:
                    if nz_only == {'N'}:
                        self.emit('\tmove.b\td1,1(a0)')
                        self.emit('\tmove.b\td0,(a0)')
                    else:
                        self.emit('\tmove.b\td0,(a0)')
                        self.emit('\tmove.b\td1,1(a0)')
            if nz_only and not (nz_only == {'N'} and not (kind == 'ext' and 0x3C00 <= val < 0x4000)):
                if nz_only == {'N'}:
                    self.emit('\ttst.b\td0')
                elif nz_only == {'Z'}:
                    self.emit('\tmove.b\td0,d2')
                    self.emit('\tor.b\td1,d2')
                else:
                    self.emit('\tmove.b\td0,d2')
                    self.emit('\trol.w\t#8,d2')
                    self.emit('\tmove.b\td1,d2')
                    self.emit('\ttst.w\td2')
            if save_c:
                self._restore_c(need_nzv)
            return

        if mn in ('LDX', 'LDY', 'LDU'):
            reg = REG16_MAP[mn[2]]
            save_c = need_c
            if save_c: self.emit('\tmove.w\tsr,d7')
            if kind == 'imm' and (val <= 127 or val >= 0xFF80):
                sval = val - 0x10000 if val >= 0x8000 else val
                self.emit(f'\tmoveq\t#{sval},{reg}')
            else:
                self._read16_to(kind, val, reg)
                if need_nzv: self.emit(f'\ttst.w\t{reg}')
            if save_c:
                self._restore_c(need_nzv)
            return

        if mn == 'LDS':
            self._read16_to(kind, val, 'd2')
            self.emit('\tlea\t(a4,d2.w),a3')
            if need_nzv: self.emit('\ttst.w\td2')
            return

        if mn in ('STX', 'STY', 'STU'):
            reg = REG16_MAP[mn[2]]
            save_c = need_c
            if save_c: self.emit('\tmove.w\tsr,d7')
            self._write16_from(kind, val, reg)
            if need_nzv: self.emit(f'\ttst.w\t{reg}')
            if save_c:
                self._restore_c(need_nzv)
            return

        if mn == 'STS':
            self.emit('\tmove.l\ta3,d2')
            self.emit('\tsub.l\ta4,d2')
            self._write16_from(kind, val, 'd2')
            if need_nzv: self.emit('\ttst.w\td2')
            return

        # ---- LEA ----
        if mn in ('LEAX', 'LEAY', 'LEAU'):
            reg = REG16_MAP[mn[3]]
            save_c = need_c or (mn == 'LEAU' and need_nzv) or (mn in ('LEAX', 'LEAY') and bool(live_after & {'N', 'V'}))
            # Fast in-place arithmetic when flags allow!
            if not save_c and not need_x and kind == 'idx_off' and not val[2] and val[0] != 'S':
                src_reg = REG16_MAP[val[0]]
                off = val[1]
                if src_reg != reg:
                    self.emit(f'\tmove.w\t{src_reg},{reg}')
                if off == 0:
                    if src_reg == reg and mn in ('LEAX', 'LEAY') and 'Z' in live_after:
                        self.emit(f'\ttst.w\t{reg}')
                elif -8 <= off <= 8:
                    self.emit(f'\t{"addq" if off > 0 else "subq"}.w\t#{abs(off)},{reg}')
                else:
                    self.emit(f'\tadd.w\t#{off},{reg}')
                return
            if not save_c and not need_x and kind == 'idx_reg' and not val[2] and val[0] != 'S':
                src_reg, acc, _ = val
                if acc == 'A':
                    self.emit('\tmove.b\td0,d2')
                    self.emit('\text.w\td2')
                elif acc == 'B':
                    self.emit('\tmove.b\td1,d2')
                    self.emit('\text.w\td2')
                else:
                    self.emit('\tmove.b\td0,d2')
                    self.emit('\trol.w\t#8,d2')
                    self.emit('\tmove.b\td1,d2')
                if REG16_MAP[src_reg] != reg:
                    self.emit(f'\tmove.w\t{REG16_MAP[src_reg]},{reg}')
                self.emit(f'\tadd.w\td2,{reg}')
                return
            if save_c: self._save_cx()
            self._ea_for_lea(kind, val)
            self.emit(f'\tmove.w\td2,{reg}')
            if mn in ('LEAX', 'LEAY') and 'Z' in live_after:
                self.emit(f'\ttst.w\t{reg}')
                if save_c:
                    self.emit('\tmove.w\tsr,d6')
                    self.emit('\tandi.w\t#$1B,d7')  # keep old X,N,V,C
                    self.emit('\tandi.w\t#$04,d6')  # keep new Z
                    self.emit('\tor.w\td7,d6')
                    self.emit('\tmove.w\td6,ccr')
            elif save_c:
                self.emit('\tmove.w\td7,ccr')
            return

        if mn == 'LEAS':
            assert kind == 'idx_off' and val[0] == 'S' and not val[2]
            off = val[1]
            if off:
                self.emit(f'\tlea\t{off}(a3),a3')
            return

        # ---- 8-bit ALU ----
        ALU8 = {
            'ADDA': ('add.b', 'd0'), 'ADDB': ('add.b', 'd1'),
            'SUBA': ('sub.b', 'd0'), 'SUBB': ('sub.b', 'd1'),
            'CMPA': ('cmp.b', 'd0'), 'CMPB': ('cmp.b', 'd1'),
            'ANDA': ('and.b', 'd0'), 'ANDB': ('and.b', 'd1'),
            'ORA':  ('or.b',  'd0'), 'ORB':  ('or.b',  'd1'),
            'EORA': ('eor.b', 'd0'), 'EORB': ('eor.b', 'd1'),
        }
        if mn in ALU8:
            op68, reg = ALU8[mn]
            pres_c = mn in ('ANDA','ANDB','ORA','ORB','EORA','EORB') and need_c
            if pres_c: self.emit('\tmove.w\tsr,d7')
            # Load operand
            if kind == 'imm':
                src = f'#${val:02X}'
            elif kind == 'ext' and 0x3C00 <= val < 0x4000:
                self._emit_hw_read8(val, 'd2')
                src = 'd2'
            else:
                ea = self._ea_to_a0(kind, val, is_write=False)
                src = ea or '(a0)'
            if mn in ('ADDA', 'ADDB') and need_h:
                # Capture exact 6809 H = ((old ^ op ^ res) & $10) for DAA!
                self.emit(f'\tmove.b\t{src},d6')
                self.emit(f'\tmove.b\t{reg},d2')
                self.emit(f'\teor.b\td6,d2')
                self.emit(f'\tadd.b\td6,{reg}')
                self.emit('\tmove.w\tsr,d7')
                self.emit(f'\teor.b\t{reg},d2')
                self.emit('\tandi.b\t#$10,d2')
                self.emit('\tmove.b\td2,_oscar_h')
                self.emit('\tmove.w\td7,ccr')
                return
            if op68 == 'eor.b' and src != 'd2' and not src.startswith('#'):
                # 68000 eor.b only supports Dn,<ea> or #imm,<ea>, NOT <ea>,Dn!
                self.emit(f'\tmove.b\t{src},d2')
                src = 'd2'
            if kind == 'imm' and op68 == 'cmp.b' and val == 0 and not need_c:
                self.emit(f'\ttst.b\t{reg}')
            elif kind == 'imm' and op68 in ('add.b', 'sub.b') and 1 <= val <= 8:
                qop = 'addq.b' if op68 == 'add.b' else 'subq.b'
                self.emit(f'\t{qop}\t#{val},{reg}')
            else:
                self.emit(f'\t{op68}\t{src},{reg}')
            if pres_c:
                self._restore_c(need_nzv)
            return

        if mn in ('ADCA', 'ADCB', 'SBCA', 'SBCB'):
            reg = 'd0' if mn.endswith('A') else 'd1'
            op68 = 'addx.b' if mn.startswith('ADC') else 'subx.b'
            if kind == 'imm':
                self.emit(f'\tmove.b\t#${val:02X},d6')
            elif kind == 'ext' and 0x3C00 <= val < 0x4000:
                self._emit_hw_read8(val, 'd6')
            else:
                ea = self._ea_to_a0(kind, val, is_write=False)
                self.emit(f'\tmove.b\t{ea or "(a0)"},d6')
            if mn in ('ADCA', 'ADCB') and need_h:
                # H = ((old ^ op ^ res) & $10)
                self.emit(f'\tmove.b\t{reg},d2')
                self.emit('\teor.b\td6,d2')
                self.emit('\tori\t#4,ccr')
                self.emit(f'\t{op68}\td6,{reg}')
                self.emit('\tmove.w\tsr,d7')
                self.emit(f'\teor.b\t{reg},d2')
                self.emit('\tandi.b\t#$10,d2')
                self.emit('\tmove.b\td2,_oscar_h')
                self.emit('\tmove.w\td7,ccr')
            else:
                self.emit('\tori\t#4,ccr')
                self.emit(f'\t{op68}\td6,{reg}')
            return

        if mn in ('BITA', 'BITB'):
            reg = 'd0' if mn == 'BITA' else 'd1'
            # Single-bit immediate test when only Z flag is live: 1-insn btst preserves C/X and doesn't touch d2!
            if kind == 'imm' and val in (1, 2, 4, 8, 16, 32, 64, 128) and not (live_after & {'N', 'V'}):
                bit = (val).bit_length() - 1
                self.emit(f'\tbtst\t#{bit},{reg}')
                return
            save_c = need_c
            if save_c: self.emit('\tmove.w\tsr,d7')
            if kind == 'imm':
                self.emit(f'\tmove.b\t{reg},d2')
                self.emit(f'\tand.b\t#${val:02X},d2')
            elif kind == 'ext' and 0x3C00 <= val < 0x4000:
                self._emit_hw_read8(val, 'd2')
                self.emit(f'\tand.b\t{reg},d2')
            else:
                ea = self._ea_to_a0(kind, val, is_write=False)
                self.emit(f'\tmove.b\t{ea or "(a0)"},d2')
                self.emit(f'\tand.b\t{reg},d2')
            if save_c:
                self._restore_c(need_nzv)
            return

        # ---- 16-bit ALU ----
        if mn in ('ADDD', 'SUBD'):
            # Branchless 68000 byte+extend arithmetic directly on d1 (low) and d0 (high)!
            # Sets ALL 5 flags (N, Z, V, C, X) identically to 16-bit 6809 ADDD/SUBD with ZERO rol/ror #8!
            op_lo = 'add.b' if mn == 'ADDD' else 'sub.b'
            op_hi = 'addx.b' if mn == 'ADDD' else 'subx.b'
            if kind == 'imm':
                hi = (val >> 8) & 0xFF
                lo = val & 0xFF
                if lo == 0 and 'Z' not in live_after:
                    if 1 <= hi <= 8:
                        qop = 'addq.b' if mn == 'ADDD' else 'subq.b'
                        self.emit(f'\t{qop}\t#{hi},d0')
                    elif hi != 0:
                        self.emit(f'\t{op_lo}\t#${hi:02X},d0')
                    elif need_nzv or need_cx:
                        self.emit('\ttst.b\td0')
                    return
                shi = hi - 256 if hi >= 128 else hi
                self.emit(f'\tmoveq\t#{shi},d6')
                if 1 <= lo <= 8:
                    qop = 'addq.b' if mn == 'ADDD' else 'subq.b'
                    self.emit(f'\t{qop}\t#{lo},d1')
                else:
                    self.emit(f'\t{op_lo}\t#${lo:02X},d1')
                self.emit(f'\t{op_hi}\td6,d0')
            else:
                ea = self._ea_to_a0(kind, val, is_write=False, is_word=True)
                if ea is not None:
                    ea_hi, ea_lo = self._offset_ea_pair(ea)
                    self.emit(f'\tmove.b\t{ea_hi},d6')
                    self.emit(f'\t{op_lo}\t{ea_lo},d1')
                else:
                    self.emit('\tmove.b\t(a0),d6')
                    self.emit(f'\t{op_lo}\t1(a0),d1')
                self.emit(f'\t{op_hi}\td6,d0')
            return

        if mn == 'CMPD':
            if kind == 'imm' and val == 0 and not (live_after & {'N', 'V', 'C', 'X'}):
                self.emit('\tmove.b\td0,d2')
                self.emit('\tor.b\td1,d2')
                return
            if kind == 'imm' and (val & 0xFF) == 0 and 'Z' not in live_after and not need_x:
                hi = (val >> 8) & 0xFF
                if hi == 0 and not need_c:
                    self.emit('\ttst.b\td0')
                else:
                    self.emit(f'\tcmp.b\t#${hi:02X},d0')
                return
            if not need_x:
                # Fast branchless 16-bit compare on (d0, d1) via sub.b + subx.b (sets exact N,Z,V,C!)
                if kind == 'imm':
                    hi = (val >> 8) & 0xFF
                    lo = val & 0xFF
                    shi = hi - 256 if hi >= 128 else hi
                    self.emit(f'\tmoveq\t#{shi},d6')
                    self.emit('\tmove.b\td0,d7')
                    self.emit('\tmove.b\td1,d2')
                    if 1 <= lo <= 8:
                        self.emit(f'\tsubq.b\t#{lo},d2')
                    else:
                        self.emit(f'\tsub.b\t#${lo:02X},d2')
                else:
                    ea = self._ea_to_a0(kind, val, is_write=False, is_word=True)
                    if ea is not None:
                        ea_hi, ea_lo = self._offset_ea_pair(ea)
                        self.emit(f'\tmove.b\t{ea_hi},d6')
                        self.emit('\tmove.b\td0,d7')
                        self.emit('\tmove.b\td1,d2')
                        self.emit(f'\tsub.b\t{ea_lo},d2')
                    else:
                        self.emit('\tmove.b\t(a0),d6')
                        self.emit('\tmove.b\td0,d7')
                        self.emit('\tmove.b\td1,d2')
                        self.emit('\tsub.b\t1(a0),d2')
                self.emit('\tsubx.b\td6,d7')
            else:
                if kind != 'imm':
                    self._read16_to(kind, val, 'd6')
                self.emit('\tmove.b\td0,d2')
                self.emit('\trol.w\t#8,d2')
                self.emit('\tmove.b\td1,d2')
                if kind == 'imm':
                    self.emit(f'\tcmp.w\t#${val:04X},d2')
                else:
                    self.emit('\tcmp.w\td6,d2')
            return

        if mn in ('CMPX', 'CMPY', 'CMPU'):
            reg = REG16_MAP[mn[3]]
            if kind == 'imm':
                if val == 0 and not need_c:
                    self.emit(f'\ttst.w\t{reg}')
                else:
                    self.emit(f'\tcmp.w\t#${val:04X},{reg}')
            else:
                ea = self._ea_to_a0(kind, val, is_write=False, is_word=True)
                if self._is_even_static_ea(kind, val, ea):
                    self.emit(f'\tcmp.w\t{ea},{reg}')
                else:
                    if ea is not None:
                        ea_hi, ea_lo = self._offset_ea_pair(ea)
                        self.emit(f'\tmove.b\t{ea_hi},d6')
                        self.emit('\trol.w\t#8,d6')
                        self.emit(f'\tmove.b\t{ea_lo},d6')
                    else:
                        self.emit('\tmove.b\t(a0),d6')
                        self.emit('\trol.w\t#8,d6')
                        self.emit('\tmove.b\t1(a0),d6')
                    self.emit(f'\tcmp.w\td6,{reg}')
            return

        if mn == 'CMPS':
            if kind != 'imm':
                self._read16_to(kind, val, 'd6')
            self.emit('\tmove.l\ta3,d2')
            self.emit('\tsub.l\ta4,d2')
            if kind == 'imm':
                self.emit(f'\tcmp.w\t#${val:04X},d2')
            else:
                self.emit('\tcmp.w\td6,d2')
            return

        # ---- Unary / RMW 8-bit ops ----
        UNARY_REG = {
            'NEGA': ('neg', 'd0'), 'NEGB': ('neg', 'd1'),
            'COMA': ('com', 'd0'), 'COMB': ('com', 'd1'),
            'LSRA': ('lsr', 'd0'), 'LSRB': ('lsr', 'd1'),
            'RORA': ('ror', 'd0'), 'RORB': ('ror', 'd1'),
            'ASRA': ('asr', 'd0'), 'ASRB': ('asr', 'd1'),
            'LSLA': ('lsl', 'd0'), 'LSLB': ('lsl', 'd1'),
            'ROLA': ('rol', 'd0'), 'ROLB': ('rol', 'd1'),
            'DECA': ('dec', 'd0'), 'DECB': ('dec', 'd1'),
            'INCA': ('inc', 'd0'), 'INCB': ('inc', 'd1'),
            'TSTA': ('tst', 'd0'), 'TSTB': ('tst', 'd1'),
            'CLRA': ('clr', 'd0'), 'CLRB': ('clr', 'd1'),
        }
        if mn in UNARY_REG or mn in ('NEG','COM','LSR','ROR','ASR','LSL','ROL','DEC','INC','TST','CLR'):
            if mn in UNARY_REG:
                uop, target = UNARY_REG[mn]
                is_mem = False
            else:
                uop = mn.lower()
                is_mem = True
                ea = self._ea_to_a0(kind, val, is_write=(uop != 'tst'))
                target = ea or '(a0)'

            if uop == 'clr':
                self.emit(f'\tclr.b\t{target}')
                if need_x:
                    self.emit('\tandi\t#$EF,ccr')
                return
            if uop == 'tst':
                save_c = need_c
                if save_c: self.emit('\tmove.w\tsr,d7')
                self.emit(f'\ttst.b\t{target}')
                if save_c:
                    self._restore_c(need_nzv)
                return
            if uop == 'neg':
                self.emit(f'\tneg.b\t{target}')
                return
            if uop == 'com':
                self.emit(f'\tnot.b\t{target}')
                if need_cx:
                    self.emit('\tori\t#$11,ccr')
                return
            if uop in ('inc', 'dec'):
                op68 = 'addq.b' if uop == 'inc' else 'subq.b'
                if need_cx:
                    # Preserve C and X while setting N, Z, V!
                    self.emit('\tmove.w\tsr,d7')
                    self.emit('\tandi.w\t#$11,d7')
                    self.emit(f'\t{op68}\t#1,{target}')
                    self.emit('\tmove.w\tsr,d6')
                    self.emit('\tandi.w\t#$0E,d6')
                    self.emit('\tor.w\td7,d6')
                    self.emit('\tmove.w\td6,ccr')
                else:
                    self.emit(f'\t{op68}\t#1,{target}')
                return
            # Shifts / rotates: 68000 only shifts memory by word, NOT byte!
            # So for memory targets, load into d2.b, shift, store back (preserving flags if needed).
            SHIFT_MAP = {'lsr': 'lsr.b', 'asr': 'asr.b', 'lsl': 'asl.b', 'rol': 'roxl.b', 'ror': 'roxr.b'}
            op68 = SHIFT_MAP[uop]
            if not is_mem:
                self.emit(f'\t{op68}\t#1,{target}')
            else:
                self.emit(f'\tmove.b\t{target},d2')
                self.emit(f'\t{op68}\t#1,d2')
                if need_nzv or need_c:
                    self.emit('\tmove.w\tsr,d7')
                    self.emit(f'\tmove.b\td2,{target}')
                    self.emit('\tmove.w\td7,ccr')
                else:
                    self.emit(f'\tmove.b\td2,{target}')
            return

        # ---- Special Inherent ----
        if mn == 'DAA':
            self.emit('\tjsr\t_oscar_daa')
            return
        if mn == 'SEX':
            save_c = need_c
            if save_c: self.emit('\tmove.w\tsr,d7')
            self.emit('\text.w\td1')
            self.emit('\tsmi\td0')
            if save_c:
                self._restore_c(need_nzv)
            return
        if mn == 'ABX':
            save_f = need_nzv or need_c
            if save_f: self.emit('\tmove.w\tsr,d7')
            self.emit('\tmoveq\t#0,d2')
            self.emit('\tmove.b\td1,d2')
            if not save_f and not need_x:
                self.emit('\tadd.w\td2,d3')
            else:
                self.emit('\tmovea.w\td3,a0')
                self.emit('\tadda.w\td2,a0')
                self.emit('\tmove.w\ta0,d3')
            if save_f: self.emit('\tmove.w\td7,ccr')
            return
        if mn == 'MUL':
            self.emit('\tand.w\t#$00FF,d0')
            self.emit('\tand.w\t#$00FF,d1')
            self.emit('\tmulu.w\td1,d0')
            self.emit('\tmove.b\td0,d1')
            if need_nzv or need_cx:
                self.emit('\tmove.w\td0,d2')
                self.emit('\tror.w\t#8,d0')
                self.emit('\ttst.w\td2')
                if need_cx:
                    # 6809 MUL: C = bit 7 of B (d1)
                    l1 = self.nxt_id()
                    self.emit('\tbtst\t#7,d1')
                    self.emit(f'\tbeq.s\t{l1}')
                    self.emit('\tori\t#$11,ccr')
                    self.emit(f'{l1}:')
            else:
                self.emit('\tror.w\t#8,d0')
            return

        # ---- TFR / EXG ----
        if mn in ('TFR', 'EXG'):
            r1, r2 = arg.split(',')
            save_f = need_nzv or need_c
            if save_f: self.emit('\tmove.w\tsr,d7')
            if mn == 'TFR':
                if r2 == 'DP':
                    pass  # DP always 0
                elif r1 == 'DP':
                    if r2 == 'A': self.emit('\tclr.b\td0')
                    elif r2 == 'B': self.emit('\tclr.b\td1')
                elif r1 == 'A' and r2 == 'B':
                    self.emit('\tmove.b\td0,d1')
                elif r1 == 'B' and r2 == 'A':
                    self.emit('\tmove.b\td1,d0')
                elif r1 == 'D' and r2 in REG16_MAP:
                    rr = REG16_MAP[r2]
                    self.emit(f'\tmove.b\td0,{rr}')
                    self.emit(f'\trol.w\t#8,{rr}')
                    self.emit(f'\tmove.b\td1,{rr}')
                elif r1 in REG16_MAP and r2 == 'D':
                    rr = REG16_MAP[r1]
                    self.emit(f'\tmove.b\t{rr},d1')
                    self.emit(f'\tmove.w\t{rr},d2')
                    self.emit('\tror.w\t#8,d2')
                    self.emit('\tmove.b\td2,d0')
                elif r1 in REG16_MAP and r2 in REG16_MAP:
                    self.emit(f'\tmove.w\t{REG16_MAP[r1]},{REG16_MAP[r2]}')
                else:
                    raise RuntimeError(f'Unhandled TFR {arg} at {a:04X}')
            else:  # EXG
                if (r1, r2) in (('A', 'B'), ('B', 'A')):
                    self.emit('\tmove.b\td0,d2')
                    self.emit('\tmove.b\td1,d0')
                    self.emit('\tmove.b\td2,d1')
                elif (r1, r2) in (('A', 'DP'), ('DP', 'A')):
                    self.emit('\tclr.b\td0')
                elif r1 in REG16_MAP and r2 in REG16_MAP:
                    self.emit(f'\tmove.w\t{REG16_MAP[r1]},d2')
                    self.emit(f'\tmove.w\t{REG16_MAP[r2]},{REG16_MAP[r1]}')
                    self.emit(f'\tmove.w\td2,{REG16_MAP[r2]}')
                else:
                    raise RuntimeError(f'Unhandled EXG {arg} at {a:04X}')
            if save_f: self.emit('\tmove.w\td7,ccr')
            return

        # ---- PSHS / PULS ----
        if mn == 'PSHS':
            regs = arg.split(',') if arg else []
            save_f = need_nzv or need_c
            if save_f: self.emit('\tmove.w\tsr,d7')
            # Push order (high to low): PC, U, Y, X, DP, B, A, CC
            for r in ('PC', 'U', 'Y', 'X', 'DP', 'B', 'A', 'CC'):
                if r not in regs: continue
                if r in REG16_MAP:
                    rr = REG16_MAP[r]
                    self.emit(f'\tmove.b\t{rr},-(a3)')
                    self.emit(f'\tmove.w\t{rr},d2')
                    self.emit('\tror.w\t#8,d2')
                    self.emit('\tmove.b\td2,-(a3)')
                elif r == 'B':
                    self.emit('\tmove.b\td1,-(a3)')
                elif r == 'A':
                    self.emit('\tmove.b\td0,-(a3)')
                else:
                    raise RuntimeError(f'Unhandled PSHS {r} at {a:04X}')
            if save_f: self.emit('\tmove.w\td7,ccr')
            return

        if mn == 'PULS':
            regs = arg.split(',') if arg else []
            has_pc = 'PC' in regs
            save_f = need_nzv or need_c
            if save_f: self.emit('\tmove.w\tsr,d7')
            # Pull order (low to high): CC, A, B, DP, X, Y, U, PC
            for r in ('CC', 'A', 'B', 'DP', 'X', 'Y', 'U'):
                if r not in regs: continue
                if r == 'A':
                    self.emit('\tmove.b\t(a3)+,d0')
                elif r == 'B':
                    self.emit('\tmove.b\t(a3)+,d1')
                elif r in REG16_MAP:
                    rr = REG16_MAP[r]
                    self.emit(f'\tmove.b\t(a3)+,{rr}')
                    self.emit(f'\trol.w\t#8,{rr}')
                    self.emit(f'\tmove.b\t(a3)+,{rr}')
                else:
                    raise RuntimeError(f'Unhandled PULS {r} at {a:04X}')
            if save_f: self.emit('\tmove.w\td7,ccr')
            if has_pc:
                self.emit('\trts')
            return

        raise RuntimeError(f'Unhandled instruction {self.which} {a:04X}: {text}')

    def generate(self):
        self.emit(f'; Auto-generated from Oscar {self.which} ROM by tools/trans6809.py')
        self.emit('\tsection\tcode,code')
        # Export key entry points
        exports = []
        if self.which == 'main':
            exports = [
                ('oscar_m_clear_all', 0x8205),
                ('oscar_m_game_init', 0x826C),
                ('oscar_m_stage_vars_init', 0x82E4),
                ('oscar_m_timer_tick', 0x88DE),
                ('oscar_m_frame', 0x897F),
                ('oscar_m_irq_handler', 0xF804),
                ('oscar_m_nmi_coin', 0xF859),
                ('oscar_m_stage_load', 0x831F),
                ('oscar_m_stage_advance', 0x8785),
                ('oscar_m_player_dead_step', 0x80DC),
                ('oscar_m_stage_cleared_step', 0x81D1),
            ]
        else:
            exports = [
                ('oscar_s_boot_copy', 0x4017),
                ('oscar_s_phase1', 0x4061),
                ('oscar_s_phase2', 0x4074),
                ('oscar_s_irq_command', 0x407F),
            ]
        for name, addr in exports:
            self.emit(f'\txdef\t_{name}')
        # External runtime helpers (emit xrefs only for symbols actually referenced below)
        externals = ('_oscar_ram', '_oscar_in0', '_oscar_in1', '_oscar_in2', '_oscar_vblank',
                     '_oscar_dsw0', '_oscar_dsw1', '_oscar_ctrl', '_oscar_scroll_x', '_oscar_scroll_y',
                     '_oscar_last_sound', '_oscar_push_sound', '_oscar_h', '_oscar_daa', '_oscar_sprite_dma',
                     '_oscar_skip_sprdma', '_oscar_pal_dirty', '_oscar_hud_dirty',
                     '_oscar_set_bank', '_oscar_sub_both', '_oscar_sub_phase1', '_oscar_sub_phase2',
                     '_oscar_sub_command', '_oscar_main_irq', '_oscar_vblank_hook',
                     f'_oscar_rd_a0_{self.pfx}', '_rd_rom_page')
        xref_pos = len(self.out)

        # Emit export aliases
        exp_by_addr = collections.defaultdict(list)
        for name, addr in exports:
            exp_by_addr[addr].append(name)

        # Emit all transcoded instructions in address order (skipping unreachable power-on self-test)
        addrs = sorted(self.code)
        for a in addrs:
            if self._is_dead_selftest(a):
                continue
            if a in exp_by_addr:
                for name in exp_by_addr[a]:
                    self.emit(f'_{name}:')
            self.emit(f'{self.lbl(a)}:')
            if self.which == 'sub' and a == 0x404C:
                self.emit('\trts')
                continue
            if self.which == 'sub' and a == 0x4081:
                # LBCC cmd_self_test skipped (self-test never invoked during gameplay)
                continue
            self.transcode_insn(a)
            if self.which == 'sub' and a == 0x4072:
                self.emit('\trts\t; end of sub phase1')

        # Tick 1 fast-path for sprites_build: preserve the only 2 gameplay side effects
        # (dying enemy frame 1 score_add + Stage 2+ enemy_0E_draw tile trigger), skip sprite writes!
        if self.which == 'main':
            self.emit('\n; Tick 1 sprites_build fast-path (skips sprite_ram generation, keeps score/enemy_0E side effects)')
            self.emit('m_sprites_tick1:')
            self.emit('\tmove.w\t#$02D6,d4')
            self.emit('.st1_lp:')
            self.emit('\tmove.b\t(a4,d4.w),d0')
            self.emit('\tbpl.s\t.st1_nx')
            self.emit('\tbtst\t#2,d0')
            self.emit('\tbne.s\t.st1_nx')
            self.emit('\tbtst\t#6,d0')
            self.emit('\tbne.s\t.st1_die')
            self.emit('\tcmpi.b\t#$0E,1(a4,d4.w)')
            self.emit('\tbne.s\t.st1_nx')
            self.emit('\ttst.b\t25(a4,d4.w)')
            self.emit('\tbpl.s\t.st1_nx')
            self.emit('\tmove.b\t#1,25(a4,d4.w)')
            self.emit('\tmove.b\t#$A7,$2A04(a4)')
            self.emit('\tmove.b\t#$D8,$2A05(a4)')
            self.emit('\tmove.b\t#$A7,$2A06(a4)')
            self.emit('\tmove.b\t#$D8,$2A07(a4)')
            self.emit('\tmove.b\t#$A7,$2A24(a4)')
            self.emit('\tmove.b\t#$D8,$2A25(a4)')
            self.emit('\tmove.b\t#$A7,$2A26(a4)')
            self.emit('\tmove.b\t#$D8,$2A27(a4)')
            self.emit('\tmove.b\t#$FF,$08E0(a4)')
            self.emit('\tmove.b\t#$FF,$08E2(a4)')
            self.emit('\tbra.s\t.st1_nx')
            self.emit('.st1_die:')
            self.emit('\tcmpi.b\t#1,22(a4,d4.w)')
            self.emit('\tbne.s\t.st1_nx')
            self.emit('\tmoveq\t#0,d2')
            self.emit('\tmove.b\t1(a4,d4.w),d2')
            self.emit('\tadd.w\t#$B61F,d2')
            self.emit('\tjsr\t_oscar_rd_a0_m')
            self.emit('\tmove.b\t(a0),d1')
            self.emit('\tmove.w\td4,-(sp)')
            self.emit('\tjsr\tm_F30A')
            self.emit('\tmove.w\t(sp)+,d4')
            self.emit('.st1_nx:')
            self.emit('\tadd.w\t#30,d4')
            self.emit('\tcmp.w\t#$04D4,d4')
            self.emit('\tbne.s\t.st1_lp')
            self.emit('\trts')

        # Emit 68000 jump tables
        self.emit('\n\tcnop\t0,4')
        for tab_addr, ents in sorted(self.jtabs.items()):
            self.emit(f'{self.pfx}_jtab_{tab_addr:04X}:')
            for e in ents:
                if e is not None and e in self.code:
                    self.emit(f'\tdc.l\t{self.lbl(e)}')
                else:
                    self.emit('\tdc.l\t0')

        # Emit 64-byte paged ROM data image + page offset table (strips dead 6809 opcodes!)
        self.emit('\n\tsection\tdata,data')
        self.emit('\tcnop\t0,4')
        if self.which == 'main':
            self.emit('\txdef\t_oscar_main_rom')
            self.emit('\txdef\t_oscar_main_ptab')
            self.emit('_oscar_main_rom:')
            self._emit_packed_bytes(self.packed_rom)
            self.emit('\tcnop\t0,2')
            self.emit('_oscar_main_ptab:')
            self._emit_words(self.page_ofs)
        else:
            self.emit('\txdef\t_oscar_sub_rom')
            self.emit('\txdef\t_oscar_sub_ptab')
            self.emit('_oscar_sub_rom:')
            self._emit_packed_bytes(self.packed_rom)
            self.emit('\tcnop\t0,2')
            self.emit('_oscar_sub_ptab:')
            self._emit_words(self.page_ofs)
        used_syms = set()
        for line in self.out[xref_pos:]:
            code_part = line.split(';', 1)[0]
            used_syms.update(re.findall(r'[A-Za-z_.][A-Za-z0-9_.]*', code_part))
        self.out[xref_pos:xref_pos] = [f'\txref\t{ext}' for ext in externals if ext in used_syms]
        return '\n'.join(self.out) + '\n'

    def _emit_packed_bytes(self, buf):
        for i in range(0, len(buf), 16):
            chunk = ','.join(f'${b:02X}' for b in buf[i:i + 16])
            self.emit(f'\tdc.b\t{chunk}')

    def _emit_words(self, words):
        for i in range(0, len(words), 16):
            chunk = ','.join(f'${w:04X}' for w in words[i:i + 16])
            self.emit(f'\tdc.w\t{chunk}')


def emit_banks(romdir, outpath):
    raw = open(os.path.join(romdir, 'ed09'), 'rb').read()
    lines = [
        '; Auto-generated from Oscar ed09 bank ROM (64KB = 4 x 16KB banks)',
        '\tsection\tdata,data',
        '\tcnop\t0,4',
        '\txdef\t_oscar_bank_rom',
        '_oscar_bank_rom:',
    ]
    for a in range(0, len(raw), 16):
        chunk = ','.join(f'${b:02X}' for b in raw[a:a + 16])
        lines.append(f'\tdc.b\t{chunk}')
    open(outpath, 'w').write('\n'.join(lines) + '\n')


def main():
    romdir, symf, covf, outdir = sys.argv[1:5]
    os.makedirs(outdir, exist_ok=True)
    spaces = AN.load_syms(symf)
    cov = pickle.load(open(covf, 'rb'))
    for which in ('main', 'sub'):
        st = AN.analyse(romdir, which, spaces, cov)
        tc = Transcoder(which, st, st['mem'])
        asm = tc.generate()
        p = os.path.join(outdir, f'game_{which}.s')
        open(p, 'w').write(asm)
        print(f'wrote {p}: {len(tc.code)} 6809 insns, {len(tc.jtabs)} jump tables, '
              f'{len(tc.packed_rom)}B paged ROM + {len(tc.page_ofs)*2}B ptab, {len(tc.out)} asm lines')
    bp = os.path.join(outdir, 'game_banks.s')
    emit_banks(romdir, bp)
    print(f'wrote {bp}: 65536 bytes')


if __name__ == '__main__':
    main()
