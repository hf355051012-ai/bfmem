#!/usr/bin/env python3
"""bfmem の関数仕様書を作る。

  python3 doc/spec/gen.py            # 全部を検査して doc/spec/bfmem_spec.adoc と images/*.drawio.svg を作る
                                     # (asciidoctor があれば docs/spec.html も作る)
  python3 doc/spec/gen.py --check    # 検査だけ(記述と関数の対応、引数の名前、フローの書き方)

入力:
  - ソース(下の FILES)。関数の定義・宣言・引数・呼び出し(関係図)はソースから自動で取り出す。
  - doc/spec/desc/*.json。関数ごとの説明(処理内容・引数の意味・戻り値・前提条件・注意事項)とフローの記述。
    書き方は doc/spec/desc/README.md。

出力:
  - doc/spec/bfmem_spec.adoc(1 つのファイル)
  - doc/spec/images/flow_*.drawio.svg / call_*.drawio.svg
    (draw.io の「編集できる SVG」。SVG として表示でき、draw.io でそのまま開いて編集できる)
  - docs/spec.html(asciidoctor があるときだけ。図を埋め込んだ 1 ファイル。GitHub Pages で公開する
    https://hf355051012-ai.github.io/bfmem/spec.html)
"""
import html
import json
import os
import re
import shutil
import subprocess
import sys
import uuid
from xml.sax.saxutils import escape as xesc

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import hw_figs  # noqa: E402  ConnectX の章の図

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SPEC = os.path.join(ROOT, "doc", "spec")
IMG = os.path.join(SPEC, "images")
DESC = os.path.join(SPEC, "desc")

# 章の順番。group はリンクの単位(同じ名前の関数がどちらの移植層のものかを決める)。
FILES = [
    ("include/bfm_port.h", ["linux", "vxworks"]),
    ("src/bfm_internal.h", ["linux", "vxworks"]),
    ("src/bfm_core.c", ["linux", "vxworks"]),
    ("src/bfm_mem.c", ["linux", "vxworks"]),
    ("src/bfm_pci.c", ["linux", "vxworks"]),
    ("src/mlx5_cmd.c", ["linux", "vxworks"]),
    ("src/mlx5_hca.c", ["linux", "vxworks"]),
    ("src/mlx5_qp.c", ["linux", "vxworks"]),
    ("src/bfm_cm.c", ["linux", "vxworks"]),
    ("src/bfm_ops.c", ["linux", "vxworks"]),
    ("src/bfm_async.c", ["linux", "vxworks"]),
    ("src/bfm_dif.c", ["linux", "vxworks"]),
    ("src/bfm_fw.c", ["linux", "vxworks"]),
    ("port/linux_vfio/port_linux.c", ["linux"]),
    ("port/vxworks/port_vxworks.c", ["vxworks"]),
    ("port/x86/bfm_x86.c", ["linux", "vxworks"]),
    ("test/bfm_test.c", ["linux"]),
]

# アセンブラの関数(C の解析では拾えない)。.globl の名前をここから取り、宣言とコメントはヘッダから取る。
# 表は ASM_CHAPTER の章の最初に置き、呼び出し側の「使用関数」からそこへリンクする。
ASM_SRC = "port/x86/bfm_x86_asm.S"
ASM_HDR = "port/x86/bfm_x86.h"
ASM_CHAPTER = "port/x86/bfm_x86.c"


def asm_funcs():
    """アセンブラのソースの .globl の名前を、書いてある順に返す。"""
    src = open(os.path.join(ROOT, ASM_SRC), encoding="utf-8").read()
    return re.findall(r"^\s*\.globl\s+(\w+)", src, re.M)


ASM_FUNCS = set(asm_funcs())

# 関数として扱うマクロ(呼び出しの関係図では、展開先の関数を呼んだことにする)。
MACRO_ALIAS = {
    "BFM_LOG": "bfm_port_log",
    "BFM_DBG": "bfm_port_log",
}
# 関数ではないマクロ(バリアとバイト順)。関係図には「マクロ」として出す。
MACROS = {"bfm_dma_wmb", "bfm_wc_flush", "bfm_mb", "bfm_rmb",
          "bfm_cpu_to_be32", "bfm_cpu_to_be64", "bfm_be32_to_cpu", "bfm_be64_to_cpu", "MHZ"}
# 関数ポインタの変数(引数ではないもの)。呼び出し先は記述の indirect で補う。
FUNC_PTR_VARS = {"s_rdmsr"}
KEYWORDS = {"if", "for", "while", "switch", "return", "sizeof", "volatile", "__asm__", "asm",
            "_Static_assert", "__attribute__", "defined", "case", "do", "else"}


# ---------------------------------------------------------------------------
# ソースの解析
# ---------------------------------------------------------------------------

def strip_code(src):
    """コメント・文字列・文字定数を同じ長さの空白に置き換える(行と位置は保つ)。"""
    out = []
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if src.startswith("/*", i):
            j = src.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append(re.sub(r"[^\n]", " ", src[i:j]))
            i = j
        elif src.startswith("//", i):
            j = src.find("\n", i)
            j = n if j < 0 else j
            out.append(" " * (j - i))
            i = j
        elif c in "\"'":
            j = i + 1
            while j < n and src[j] != c:
                j += 2 if src[j] == "\\" else 1
            j += 1
            out.append(c + re.sub(r"[^\n]", " ", src[i + 1:j - 1]) + c)
            i = j
        elif c == "#" and (i == 0 or src[i - 1] == "\n"):
            j = i
            while True:  # 前処理の行(継続行を含む)は消す
                k = src.find("\n", j)
                if k < 0:
                    k = n
                if k > 0 and src[k - 1] == "\\":
                    j = k + 1
                    continue
                break
            out.append(re.sub(r"[^\n]", " ", src[i:k]))
            i = k
        else:
            out.append(c)
            i += 1
    return "".join(out)


def split_params(s):
    parts, depth, cur = [], 0, ""
    for c in s:
        if c in "([":
            depth += 1
        elif c in ")]":
            depth -= 1
        if c == "," and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += c
    if cur.strip():
        parts.append(cur)
    res = []
    for p in parts:
        p = " ".join(p.split())
        if p in ("void", ""):
            continue
        if p == "...":
            res.append(("...", "..."))
            continue
        m = re.match(r"^(.*?)([A-Za-z_]\w*)\s*((?:\[[^\]]*\])*)$", p)
        typ = (m.group(1) + m.group(3)).strip() if m else p
        res.append((typ.replace(" *", " *").strip(), m.group(2) if m else p))
    return res


def parse_file(rel):
    path = os.path.join(ROOT, rel)
    src = open(path, encoding="utf-8").read()
    code = strip_code(src)
    funcs = []
    i, n, depth = 0, len(code), 0
    while i < n:
        c = code[i]
        if c == "{":
            if depth == 0:
                # 直前の宣言部(前の ; か } の後ろから { まで)
                start = max(code.rfind(";", 0, i), code.rfind("}", 0, i)) + 1
                head = code[start:i]
                m = re.search(r"([A-Za-z_]\w*)\s*\(([^()]*(?:\([^()]*\)[^()]*)*)\)\s*$", head)
                if m and not re.search(r"\b(struct|enum|union)\s+\w*\s*$", head.strip()) and "=" not in head:
                    # 本体の終わり
                    d, j = 0, i
                    while j < n:
                        if code[j] == "{":
                            d += 1
                        elif code[j] == "}":
                            d -= 1
                            if d == 0:
                                break
                        j += 1
                    name = m.group(1)
                    decl = " ".join(src[start:i].split())
                    decl = re.sub(r"^.*?\*/\s*", "", decl) if "*/" in decl else decl
                    line = src.count("\n", 0, start + len(head) - len(head.lstrip())) + 1
                    body = code[i + 1:j]
                    params = split_params(m.group(2))
                    funcs.append({
                        "file": rel, "name": name, "decl": " ".join(code[start:i].split()),
                        "line": line, "body": body, "params": params,
                        "static": bool(re.search(r"\bstatic\b", head)),
                    })
                    i = j + 1
                    continue
            depth += 1
        elif c == "}":
            depth -= 1
        i += 1
    return funcs


def calls_in(body, params):
    names = []
    pnames = {p[1] for p in params}
    for m in re.finditer(r"\b([A-Za-z_]\w*)\s*\(", body):
        nm = m.group(1)
        if nm in KEYWORDS:
            continue
        # 型変換 (uint32_t)(x) の型名は ( の直前が ) なので拾わない。宣言の型 + 名前( は関数の定義だけ。
        nm = MACRO_ALIAS.get(nm, nm)
        if nm not in names:
            names.append(nm)
    return names, pnames


def build_graph():
    allf = []
    for rel, groups in FILES:
        for f in parse_file(rel):
            f["groups"] = groups
            f["id"] = (rel, f["name"])
            allf.append(f)
    by_group = {}
    for f in allf:
        for g in f["groups"]:
            by_group.setdefault(g, []).append(f)

    def resolve(caller, nm, group):
        cands = [f for f in by_group[group] if f["name"] == nm]
        same = [f for f in cands if f["file"] == caller["file"]]
        if same:
            return same[0]
        # ヘッダの static inline の関数は、そのヘッダを読み込んだどのファイルからも呼べる
        glob = [f for f in cands if not f["static"] or f["file"].endswith(".h")]
        return glob[0] if glob else None

    for f in allf:
        f["callees"] = []      # [(表示名, 関数 or None, 種別)]
        f["callers"] = []
    for f in allf:
        names, pnames = calls_in(f["body"], f["params"])
        seen = set()
        for nm in names:
            if nm in MACROS:
                key = ("macro", nm)
                if key not in seen:
                    f["callees"].append((nm, None, "macro"))
                    seen.add(key)
                continue
            if nm in pnames or nm in FUNC_PTR_VARS:
                continue  # 関数ポインタの引数・変数(記述の indirect で補う)
            if nm in ASM_FUNCS:
                if ("a", nm) not in seen:
                    f["callees"].append((nm, None, "asm"))
                    seen.add(("a", nm))
                continue
            targets = []
            for g in f["groups"]:
                t = resolve(f, nm, g)
                if t is not None and t not in targets:
                    targets.append(t)
            if targets:
                for t in targets:
                    if ("f", t["id"]) not in seen:
                        f["callees"].append((nm, t, "func"))
                        seen.add(("f", t["id"]))
                        t["callers"].append((f, "direct"))
            elif ("x", nm) not in seen:
                f["callees"].append((nm, None, "ext"))
                seen.add(("x", nm))
    # 同じファイルに同じ名前の定義が 2 つ(#if の両側。ビルドに入るのはどちらか 1 つ)。呼び出し元は両方に付ける。
    dups = {}
    for f in allf:
        dups.setdefault(f["id"], []).append(f)
    for group in dups.values():
        if len(group) > 1:
            callers = [c for g in group for c in g["callers"]]
            for g in group:
                g["dup"] = True
                g["callers"] = list(callers)
    return allf


# ---------------------------------------------------------------------------
# 文字の幅と折り返し
# ---------------------------------------------------------------------------

FONT = 12
LINE_H = 15


def tw(s):
    return sum(6.8 if ord(ch) < 0x80 else 12.2 for ch in s)


def wrap(text, maxw):
    lines = []
    for para in str(text).split("\n"):
        cur = ""
        for ch in para:
            if tw(cur + ch) > maxw and cur:
                # 英数字の途中なら、直前の区切りで折る
                k = max(cur.rfind(" "), cur.rfind(","), cur.rfind("("), cur.rfind("="))
                if k > len(cur) // 2 and ord(ch) < 0x80 and ch != " ":
                    lines.append(cur[:k + 1].rstrip())
                    cur = cur[k + 1:].lstrip() + ch
                else:
                    lines.append(cur.rstrip())
                    cur = ch.lstrip()
            else:
                cur += ch
        lines.append(cur)
    return lines


# ---------------------------------------------------------------------------
# フロー図の配置
# ---------------------------------------------------------------------------

VGAP, HGAP = 26, 36
BOX_W, DIA_W = 220, 250

KINDS = {"do", "call", "if", "while", "loop", "dowhile", "switch", "return", "break", "continue",
         "goto", "label", "end", "group"}
GRP_PAD, GRP_HEAD = 14, 26   # group の枠の内側の余白と、見出しの帯の高さ


class FlowError(Exception):
    pass


def step_kind(st):
    if not isinstance(st, dict):
        raise FlowError("手順は {...} で書く: %r" % (st,))
    ks = [k for k in st if k in KINDS]
    if len(ks) != 1:
        raise FlowError("手順の種類が 1 つでない: %r" % (st,))
    allowed = {"do": set(), "call": set(), "return": set(), "break": set(), "continue": set(),
               "goto": set(), "label": set(), "end": set(),
               "if": {"then", "else", "yes", "no"}, "while": {"body"}, "loop": {"body"},
               "dowhile": {"body"}, "switch": {"cases", "layout"}, "group": {"body"}}[ks[0]]
    extra = set(st) - {ks[0]} - allowed
    if extra:
        raise FlowError("%s に使えない項目 %s" % (ks[0], sorted(extra)))
    return ks[0]


def split_switch(st):
    """switch を (case の比べ方の文と本体の組の並び, default の本体) に分ける。
    cases: [{"case": "値", "body": [...]}, ..., {"default": true, "body": [...]}]"""
    expr = st["switch"]
    cases = st["cases"]
    default = [c for c in cases if c.get("default")]
    normal = []
    for c in cases:
        if c.get("default"):
            continue
        if set(c) - {"case", "body"}:
            raise FlowError("switch の case に使えない項目: %r" % (c,))
        normal.append(("%s が %s ?" % (expr, c["case"]), c.get("body", [])))
    return normal, (default[0].get("body", []) if default else [])


def split_elseif(st):
    """if A {X} else if B {Y} ... else {Z} の連なりなら ([(A, X), (B, Y), ...], Z) を返す。連なりでなければ None。
    (else が「if 1 つだけ」のときを連なりとみなす。はい / いいえ の名前を変えた if は対象にしない)"""
    rows, cur = [], st
    while True:
        if "yes" in cur or "no" in cur:
            return None
        rows.append((cur["if"], cur.get("then", [])))
        els = cur.get("else", [])
        if len(els) == 1 and isinstance(els[0], dict) and step_kind(els[0]) == "if":
            cur = els[0]
            continue
        return (rows, els) if len(rows) >= 2 else None


def lone_return(body):
    """本体が return 1 つだけなら、その手順を返す(ひし形の横に置く)。そうでなければ None。"""
    if isinstance(body, list) and len(body) == 1 and isinstance(body[0], dict) and step_kind(body[0]) == "return":
        return body[0]
    return None


def return_text(st):
    v = st["return"]
    return "戻る: %s" % v if v not in ("", True) else "戻る"


def side_if(st):
    """if の片方の枝が return 1 つだけなら (横に置く return, その枝の名前, もう片方の枝, その名前) を返す。
    return をひし形の右に置き、もう片方の枝はひし形の真下へ続ける(縦を詰める)。"""
    yes, no = st.get("yes", "はい"), st.get("no", "いいえ")
    t, e = st.get("then", []), st.get("else", [])
    if lone_return(t):
        return lone_return(t), yes, e, no
    if lone_return(e):
        return lone_return(e), no, t, yes
    return None


def columns_of(st):
    """列に並べて描く switch("layout": "columns")なら [(case のラベル, 本体), ...] を返す(default は最後の列)。"""
    if st.get("layout") is None:
        return None
    if st["layout"] != "columns":
        raise FlowError("switch の layout は columns だけ: %r" % (st["layout"],))
    cols = []
    for c in st["cases"]:
        if set(c) - {"case", "body", "default"}:
            raise FlowError("switch の case に使えない項目: %r" % (c,))
        lab = c.get("case", "")
        if c.get("default"):
            lab = "default(%s)" % lab if lab else "default"
        cols.append((lab, c.get("body", [])))
    cols.sort(key=lambda t: t[0].startswith("default"))
    return cols


def ladder_of(st, k):
    """梯子の形に描く手順なら (比べる文と本体の組の並び, 最後の本体) を返す。"""
    if k == "switch":
        if st.get("layout") is not None:
            return None
        return split_switch(st)
    if k == "if":
        return split_elseif(st)
    return None


def node_size(kind, text):
    if kind in ("if", "while", "dowhile"):
        lines = wrap(text, DIA_W - 90)
        return DIA_W, max(56, len(lines) * LINE_H + 34), lines
    if kind in ("start", "end", "return"):
        lines = wrap(text, 190)
        return 210, max(34, len(lines) * LINE_H + 14), lines
    if kind == "label":
        lines = wrap(text, 110)
        return 130, max(30, len(lines) * LINE_H + 12), lines
    if kind == "loop":
        lines = wrap(text, BOX_W - 50)
        return BOX_W, max(40, len(lines) * LINE_H + 16), lines
    lines = wrap(text, BOX_W - (34 if kind == "call" else 16))
    return BOX_W, max(36, len(lines) * LINE_H + 14), lines


class Layout:
    def __init__(self):
        self.nodes = []
        self.edges = []
        self.labels = {}      # goto のラベル名 -> node
        self.gotos = []       # (prefix, label, edge_label)
        self.loops = []       # ループの文脈
        self.n = 0
        self.max_x = 0

    def new_node(self, kind, text, cx, y):
        w, h, lines = node_size(kind, text)
        self.n += 1
        nd = {"id": "n%d" % self.n, "kind": kind, "text": text, "lines": lines,
              "x": cx - w / 2, "y": y, "w": w, "h": h}
        self.nodes.append(nd)
        self.max_x = max(self.max_x, cx + w / 2)
        return nd

    def side_route(self, src, pts, lane_x):
        """break / goto の線を、右の通路 lane_x まで横へ出す。四角い箱から直接出るときは箱の右の辺の中央から出す
        (下へ出すと、次の箱へ入る合流の線と重なって読み違える)。"""
        nd = next((n for n in self.nodes if n["id"] == src), None)
        if len(pts) == 1 and nd is not None and nd["kind"] not in ("if", "loop"):
            y = nd["y"] + nd["h"] / 2
            return [(nd["x"] + nd["w"], y), (lane_x, y)]
        lx, ly = pts[-1]
        return list(pts) + [(lx, ly + 8), (lane_x, ly + 8)]

    # --- 大きさを測る(中心からの左右の幅と高さ)---
    def measure(self, steps):
        L = R = H = 0
        first = True
        for st in steps:
            k = step_kind(st)
            if k in ("break", "continue", "goto"):
                continue
            l, r, h = self.measure1(st, k)
            L, R = max(L, l), max(R, r)
            H += h + (0 if first else VGAP)
            first = False
        return L, R, H

    def ladder_geom(self, normal, default):
        """梯子(switch・else if の連なり)の寸法。比べるひし形を縦に並べ、はいなら右の列へ本体を置く。
        戻り値: (段ごとの (文, 本体, ひし形の高さ, 本体の高さ), 最後の本体, 本体の列の中心までの距離,
                 合流の通路までの距離, 最後の本体の (L, R, H))"""
        rows, Lmax, Rmax = [], 0, 0
        for text, body in normal:
            _, dh, _ = node_size("if", text)
            Lb, Rb, Hb = self.measure(body) if body else (0, 0, 0)
            Lmax, Rmax = max(Lmax, Lb), max(Rmax, Rb)
            if lone_return(body):
                Hb = -1 - Hb    # 横に並べる印(高さは switch_row_h で見る)
            rows.append((text, body, dh, Hb))
        bx_off = DIA_W / 2 + HGAP + max(Lmax, 40)
        lane_off = bx_off + max(Rmax, 40) + HGAP / 2
        return rows, default, bx_off, lane_off, (self.measure(default) if default else (0, 0, 0))

    @staticmethod
    def switch_row_h(dh, body, Hb):
        """case 1 つぶんの高さ(本体はひし形の中央より VGAP 下から始める。return だけの本体はひし形と同じ高さ)。"""
        if Hb < 0:
            return max(dh, -1 - Hb)
        return max(dh, dh / 2 + VGAP + Hb) if body else dh

    COL_BUS, COL_TOP = 18, 26   # 列に並べる switch: ひし形の下から横の線まで / 横の線から列の先頭まで

    def columns_geom(self, st):
        """列に並べる switch の寸法。戻り値: (列, 列ごとの (L, R, H), 列の中心の cx からの距離, ひし形の高さ,
        全体の (L, R, H))"""
        cols = columns_of(st)
        dw, dh, _ = node_size("if", st["switch"])
        ms = []
        for lab, body in cols:
            Lb, Rb, Hb = self.measure(body) if body else (0, 0, 0)
            ms.append((max(Lb, 40), max(Rb, tw(lab) + 14), Hb))
        offs = [0]
        for i in range(1, len(cols)):
            offs.append(offs[-1] + ms[i - 1][1] + HGAP + ms[i][0])
        H = dh + self.COL_BUS + self.COL_TOP + max(m[2] for m in ms) + VGAP / 2
        L = max(dw / 2, ms[0][0])
        R = max(dw / 2, offs[-1] + ms[-1][1])
        return cols, ms, offs, dh, (L, R, H)

    def measure1(self, st, k):
        if k == "switch" and columns_of(st):
            return self.columns_geom(st)[4]
        lad = ladder_of(st, k)
        if lad:
            rows, default, bx_off, lane_off, (Ld, Rd, Hd) = self.ladder_geom(*lad)
            H = sum(self.switch_row_h(dh, body, Hb) + VGAP for _, body, dh, Hb in rows)
            H += (Hd + VGAP) if default else 0
            return max(DIA_W / 2, Ld), max(lane_off + 10, Rd), H - VGAP + VGAP / 2
        if k in ("do", "call", "return", "label", "end"):
            w, h, _ = node_size(k, st[k] if isinstance(st[k], str) else "")
            return w / 2, w / 2, h
        if k == "group":
            # 枠の左上の見出しが、中央を下りる線にかからないだけの幅を左に取る
            Lb, Rb, Hb = self.measure(st.get("body", []))
            L = max(Lb + GRP_PAD, tw(st["group"]) * 1.15 + 8 + 16)   # 見出しは太字なので 1 割余計に見る
            return L, Rb + GRP_PAD, GRP_HEAD + Hb + GRP_PAD
        if k == "if" and side_if(st):
            ret, _, other, _ = side_if(st)
            dw, dh, _ = node_size("if", st["if"])
            rw, rh, _ = node_size("return", return_text(ret))
            hh = max(dh, rh)
            Lo, Ro, Ho = self.measure(other)
            L = max(Lo, dw / 2)
            R = max(Ro, dw / 2 + HGAP + rw)
            return L, R, hh + ((VGAP + Ho) if other else 0)
        if k == "if":
            dw, dh, _ = node_size("if", st["if"])
            L1, R1, H1 = self.measure(st.get("then", []))
            L2, R2, H2 = self.measure(st.get("else", []))
            L = max(L1, dw / 2)
            if st.get("else"):
                off = max(R1, dw / 2) + HGAP + L2
                R = off + R2
            else:
                R = max(R1, dw / 2) + HGAP
            H = dh + VGAP + max(H1, H2) + VGAP
            return L, R, H
        if k in ("while", "loop", "dowhile"):
            kind = "loop" if k == "loop" else "while"
            dw, dh, _ = node_size(kind, st[k])
            Lb, Rb, Hb = self.measure(st.get("body", []))
            L = max(Lb, dw / 2) + HGAP
            R = max(Rb, dw / 2) + HGAP + 14
            H = dh + VGAP + Hb + VGAP * 2
            return L, R, H
        raise FlowError("不明な手順 %r" % (st,))

    # --- 置く ---
    def connect(self, outs, target, tx=None, ty=None):
        """outs(前の手順から伸びる線)を target の上辺の中央へつなぐ。"""
        if tx is None:
            tx, ty = target["x"] + target["w"] / 2, target["y"]
        for src, pts, lab in outs:
            lx, ly = pts[-1]
            route = list(pts)
            if abs(lx - tx) > 0.5:
                midy = ty - VGAP / 2
                if ly > midy:
                    midy = ly + 6
                route += [(lx, midy), (tx, midy)]
            route.append((tx, ty))
            self.edges.append({"src": src, "dst": target["id"], "pts": dedup(route), "label": lab})

    def place(self, steps, cx, y, outs):
        """steps を中心 cx・上端 y から置く。outs は入ってくる線。戻り値: (出ていく線, 下端 y)"""
        first = True
        for st in steps:
            k = step_kind(st)
            if k == "break":
                if not self.loops:
                    raise FlowError("ループの外で break")
                self.loops[-1]["breaks"] += outs
                outs = []
                continue
            if k == "continue":
                if not self.loops:
                    raise FlowError("ループの外で continue")
                self.loops[-1]["conts"] += outs
                outs = []
                continue
            if k == "goto":
                for o in outs:
                    self.gotos.append((o, st["goto"]))
                outs = []
                continue
            if not first:
                y += VGAP
            first = False
            outs, y = self.place1(st, k, cx, y, outs)
        return outs, y

    def place_ladder(self, lad, cx, y, outs):
        """switch・else if の連なりを梯子の形に置く(段が多くても横に広がらない)。
        左の列: 比べるひし形を上から順に(いいえ = 下の段へ)。右の列: その段の本体(はい = 右へ)。
        本体の終わりは右の合流の通路へ出て、下でまとまる。どれにも合わなければ左の列の下の最後の本体へ。"""
        rows, default, bx_off, lane_off, _ = self.ladder_geom(*lad)
        bx, lane = cx + bx_off, cx + lane_off
        joined = []                                   # 本体から合流の通路へ出た線
        cur_in, yy = outs, y
        for text, body, dh, Hb in rows:
            d = self.new_node("if", text, cx, yy)
            self.connect(cur_in, d)
            cy = yy + dh / 2
            if Hb < 0:
                # return だけ: ひし形の右に同じ高さで置く
                rh = -1 - Hb
                nd = self.new_node("return", return_text(body[0]), bx, cy - rh / 2)
                self.edges.append({"src": d["id"], "dst": nd["id"], "label": "はい",
                                   "pts": [(cx + d["w"] / 2, cy), (nd["x"], cy)]})
                cur_in = [(d["id"], [(cx, yy + dh)], "いいえ")]
                yy += self.switch_row_h(dh, body, Hb) + VGAP
                continue
            into = [(d["id"], [(cx + d["w"] / 2, cy), (bx, cy)], "はい")]
            ob, bb = self.place(body, bx, cy + VGAP, into) if body else (into, cy)
            for src, pts, lab in ob:
                lx, ly = pts[-1]
                joined.append((src, dedup(list(pts) + [(lx, ly + 8), (lane, ly + 8)]), lab))
            cur_in = [(d["id"], [(cx, yy + dh)], "いいえ")]
            yy += self.switch_row_h(dh, body, Hb) + VGAP
        if default:
            od, end_y = self.place(default, cx, yy, cur_in)
        else:
            od, end_y = cur_in, yy - VGAP
        bottom = end_y + VGAP / 2
        res = [(src, pts + [(pts[-1][0], bottom)], lab) for src, pts, lab in od]
        res += [(src, pts + [(lane, bottom)], lab) for src, pts, lab in joined]
        return res, bottom

    def place_columns(self, st, cx, y, outs):
        """switch を列に並べて置く。ひし形の下の横の線から、case ごとの列(左から case の順、default は右端)へ
        分かれる。列の先頭の上に case の値を書く。"""
        cols, ms, offs, dh, (L, R, H) = self.columns_geom(st)
        d = self.new_node("if", st["switch"], cx, y)
        self.connect(outs, d)
        bus = y + dh + self.COL_BUS
        top = bus + self.COL_TOP
        bottom = y + H
        res = []
        for (lab, body), off in zip(cols, offs):
            x = cx + off
            pts = [(cx, y + dh), (cx, bus)] + ([(x, bus)] if off else [])
            n0 = len(self.edges)
            if body:
                ob, _ = self.place(body, x, top, [(d["id"], pts, lab)])
            else:
                ob = [(d["id"], pts + [(x, top)], lab)]
            # 列へ入る線のラベルは、横の線の下・列の先頭の上に置く(ひし形の下で重ならないように)
            for e in self.edges[n0:]:
                if e["src"] == d["id"] and e.get("label") == lab:
                    e["lpos"] = (x + 5, bus + 15)
            res += [(src, p + [(p[-1][0], bottom)], l) for src, p, l in ob]
        self.max_x = max(self.max_x, cx + R)
        return res, bottom

    def place1(self, st, k, cx, y, outs):
        if k == "switch" and columns_of(st):
            return self.place_columns(st, cx, y, outs)
        lad = ladder_of(st, k)
        if lad:
            return self.place_ladder(lad, cx, y, outs)
        if k in ("do", "call", "label"):
            nd = self.new_node(k, st[k], cx, y)
            self.connect(outs, nd)
            if k == "label":
                self.labels[st["label"]] = nd
            return [(nd["id"], [(cx, y + nd["h"])], "")], y + nd["h"]
        if k == "group":
            # 枠(線より先に描く)を置き、その中に本体を置く。制御の流れは本体のまま(枠は見た目だけ)
            L, R, H = self.measure1(st, k)
            self.n += 1
            frame = {"id": "n%d" % self.n, "kind": "grp", "text": st["group"], "lines": [st["group"]],
                     "x": cx - L, "y": y, "w": L + R, "h": H, "dashed": True}
            self.nodes.append(frame)
            self.max_x = max(self.max_x, cx + R)
            # 入ってくる線は、枠の外で中央に寄せてから上辺の中央へ入れる(枠の中で横へ曲がらないように)
            into = []
            for src, pts, lab in outs:
                lx, ly = pts[-1]
                route = list(pts)
                if abs(lx - cx) > 0.5:
                    midy = max(y - VGAP / 2, ly + 6)
                    route += [(lx, midy), (cx, midy)]
                into.append((src, route + [(cx, y)], lab))
            ob, bb = self.place(st.get("body", []), cx, y + GRP_HEAD, into)
            bottom = y + H
            return [(src, pts + [(pts[-1][0], bottom)], lab) for src, pts, lab in ob], bottom
        if k in ("return", "end"):
            text = st[k] if k == "end" else return_text(st)
            nd = self.new_node("return", text, cx, y)
            self.connect(outs, nd)
            return [], y + nd["h"]
        if k == "if" and side_if(st):
            # 片方の枝が return だけ: return をひし形の右に同じ高さで置き、もう片方は真下へ続ける
            ret, rlab, other, olab = side_if(st)
            _, dh, _ = node_size("if", st["if"])
            rw, rh, _ = node_size("return", return_text(ret))
            hh = max(dh, rh)
            d = self.new_node("if", st["if"], cx, y + (hh - dh) / 2)
            self.connect(outs, d)
            cy = d["y"] + dh / 2
            nd = self.new_node("return", return_text(ret), cx + d["w"] / 2 + HGAP + rw / 2, cy - rh / 2)
            self.edges.append({"src": d["id"], "dst": nd["id"], "label": rlab,
                               "pts": [(cx + d["w"] / 2, cy), (nd["x"], cy)]})
            down = [(d["id"], [(cx, d["y"] + dh)], olab)]
            if other:
                return self.place(other, cx, y + hh + VGAP, down)
            return [(down[0][0], down[0][1] + [(cx, y + hh)], olab)], y + hh
        if k == "if":
            yes, no = st.get("yes", "はい"), st.get("no", "いいえ")
            d = self.new_node("if", st["if"], cx, y)
            self.connect(outs, d)
            dw, dh = d["w"], d["h"]
            cy = y + dh / 2
            top = y + dh + VGAP
            L1, R1, H1 = self.measure(st.get("then", []))
            L2, R2, H2 = self.measure(st.get("else", []))
            bottom = top + max(H1, H2)
            res = []
            # はい: 真下
            if st.get("then"):
                o1, b1 = self.place(st["then"], cx, top, [(d["id"], [(cx, y + dh)], yes)])
            else:
                o1 = [(d["id"], [(cx, y + dh)], yes)]
            for src, pts, lab in o1:
                res.append((src, pts + [(pts[-1][0], bottom)], lab))
            # いいえ: 右
            if st.get("else"):
                ecx = cx + max(R1, dw / 2) + HGAP + L2
                o2, b2 = self.place(st["else"], ecx, top, [(d["id"], [(cx + dw / 2, cy), (ecx, cy)], no)])
                for src, pts, lab in o2:
                    res.append((src, pts + [(pts[-1][0], bottom)], lab))
            else:
                lane = cx + max(R1, dw / 2) + HGAP / 2
                res.append((d["id"], [(cx + dw / 2, cy), (lane, cy), (lane, bottom)], no))
            return res, bottom
        if k in ("while", "loop", "dowhile"):
            Lb, Rb, Hb = self.measure(st.get("body", []))
            kind = "loop" if k == "loop" else "while"
            dw, _, _ = node_size(kind, st[k])
            lane_l = cx - max(Lb, dw / 2) - HGAP / 2
            lane_r = cx + max(Rb, dw / 2) + HGAP / 2
            ctx = {"breaks": [], "conts": []}
            if k in ("while", "loop"):
                d = self.new_node("if" if k == "while" else "loop", st[k], cx, y)
                self.connect(outs, d)
                cy = d["y"] + d["h"] / 2
                self.loops.append(ctx)
                first_out = [(d["id"], [(cx, y + d["h"])], "はい" if k == "while" else "")]
                ob, bb = self.place(st.get("body", []), cx, y + d["h"] + VGAP, first_out)
                self.loops.pop()
                back_y = bb + VGAP / 2
                left_x = d["x"]
                for src, pts, lab in ob:
                    lx, ly = pts[-1]
                    yy = max(back_y, ly + 6)
                    self.edges.append({"src": src, "dst": d["id"], "label": lab,
                                       "pts": dedup(pts + [(lx, yy), (lane_l, yy), (lane_l, cy), (left_x, cy)])})
                for src, pts, lab in ctx["conts"]:
                    # continue: その場ですぐ左の通路へ出る(下へ伸ばすと後ろの箱を貫く)
                    lx, ly = pts[-1]
                    self.edges.append({"src": src, "dst": d["id"], "label": lab,
                                       "pts": dedup(pts + [(lx, ly + 8), (lane_l - 6, ly + 8), (lane_l - 6, cy),
                                                           (left_x, cy)])})
                bottom = bb + VGAP * 2
                res = []
                if k == "while":
                    res.append((d["id"], [(cx + d["w"] / 2, cy), (lane_r, cy), (lane_r, bottom)], "いいえ"))
                for src, pts, lab in ctx["breaks"]:
                    side = self.side_route(src, pts, lane_r + 8)
                    res.append((src, side + [(lane_r + 8, bottom)], lab))
                return res, bottom
            # dowhile: 本体 -> 条件。はい = 本体の先頭へ戻る
            self.loops.append(ctx)
            entry_y = y
            ob, bb = self.place(st.get("body", []), cx, y, outs)
            self.loops.pop()
            d = self.new_node("if", st[k], cx, bb + VGAP)
            self.connect(ob + ctx["conts"], d)
            cy = d["y"] + d["h"] / 2
            body_entry = [nd for nd in self.nodes if abs(nd["y"] - entry_y) < 0.5 and abs(nd["x"] + nd["w"] / 2 - cx) < 0.5]
            if body_entry:
                tgt = body_entry[0]
                self.edges.append({"src": d["id"], "dst": tgt["id"], "label": "はい",
                                   "pts": [(d["x"], cy), (lane_l, cy), (lane_l, entry_y - 6),
                                           (cx - 10, entry_y - 6), (cx - 10, entry_y)]})
            bottom = d["y"] + d["h"] + VGAP
            res = [(d["id"], [(cx, d["y"] + d["h"]), (cx, bottom)], "いいえ")]
            for src, pts, lab in ctx["breaks"]:
                side = self.side_route(src, pts, lane_r + 8)
                res.append((src, side + [(lane_r + 8, bottom)], lab))
            return res, bottom
        raise FlowError("不明な手順 %r" % (st,))


def dedup(pts):
    out = []
    for p in pts:
        if not out or abs(out[-1][0] - p[0]) > 0.01 or abs(out[-1][1] - p[1]) > 0.01:
            out.append(p)
    # 一直線に並ぶ途中の点を外す
    res = []
    for p in out:
        while len(res) >= 2 and ((abs(res[-2][0] - res[-1][0]) < 0.01 and abs(res[-1][0] - p[0]) < 0.01) or
                                 (abs(res[-2][1] - res[-1][1]) < 0.01 and abs(res[-1][1] - p[1]) < 0.01)):
            res.pop()
        res.append(p)
    return res


def layout_flow(fname, steps, start_text=None):
    lay = Layout()
    L, R, H = lay.measure(steps)
    cx = max(L, 105) + 30
    start = lay.new_node("start", start_text or "開始: %s()" % fname, cx, 20)
    outs, y = lay.place(steps, cx, start["y"] + start["h"] + VGAP,
                        [(start["id"], [(cx, start["y"] + start["h"])], "")])
    if outs:
        end = lay.new_node("end", "終了", cx, y + VGAP)
        lay.connect(outs, end)
    # goto: 右の外側の通路を通してラベルへ
    lane = lay.max_x + 24
    for (src, pts, lab), name in lay.gotos:
        if name not in lay.labels:
            raise FlowError("goto の行き先のラベル %s が無い" % name)
        t = lay.labels[name]
        ty = t["y"] + t["h"] / 2
        side = lay.side_route(src, pts, lane)
        lay.edges.append({"src": src, "dst": t["id"], "label": lab,
                          "pts": dedup(side + [(lane, ty), (t["x"] + t["w"], ty)])})
        lane += 10
    return lay


# ---------------------------------------------------------------------------
# 関係図の配置
# ---------------------------------------------------------------------------

def layout_call(f, extra_callers, extra_callees, entry_note):
    lay = Layout()
    rows_l, rows_r = [], []
    for c, how in f["callers"]:
        rows_l.append(("%s()" % c["name"], c["file"], "func", how == "indirect"))
    for nm, how in extra_callers:
        rows_l.append((nm, "", "note" if how == "note" else "func", True))
    for nm, t, kind in f["callees"]:
        if kind == "func":
            rows_r.append(("%s()" % nm, t["file"], "func", False))
        elif kind == "macro":
            rows_r.append(("%s()" % nm, "マクロ", "ext", False))
        elif kind == "asm":
            rows_r.append(("%s()" % nm, "アセンブラ", "ext", False))
        else:
            rows_r.append(("%s()" % nm, "外部", "ext", False))
    for nm in extra_callees:
        rows_r.append(("%s()" % nm, "関数ポインタ経由", "func", True))
    W = 230
    gap = 12

    def h_of(r):
        return 2 * LINE_H + 12 if r[1] else LINE_H + 16

    hl = sum(h_of(r) + gap for r in rows_l)
    hr = sum(h_of(r) + gap for r in rows_r)
    total = max(hl, hr, 60)
    xl, xc, xr = 20, 20 + W + 90, 20 + 2 * (W + 90)
    ch = 2 * LINE_H + 16
    center = {"id": "c", "kind": "center", "text": "%s()\n%s" % (f["name"], f["file"]),
              "lines": ["%s()" % f["name"], f["file"]], "x": xc, "y": 20 + total / 2 - ch / 2,
              "w": W, "h": ch}
    lay.nodes.append(center)
    ccy = center["y"] + ch / 2
    y = 20 + (total - hl) / 2
    for i, r in enumerate(rows_l):
        h = h_of(r)
        nd = {"id": "l%d" % i, "kind": r[2], "text": "", "lines": [r[0]] + ([r[1]] if r[1] else []),
              "x": xl, "y": y, "w": W, "h": h, "dashed": r[3]}
        lay.nodes.append(nd)
        ny = y + h / 2
        mx = xl + W + 45
        lay.edges.append({"src": nd["id"], "dst": "c", "label": "", "dashed": r[3],
                          "pts": dedup([(xl + W, ny), (mx, ny), (mx, ccy), (xc, ccy)])})
        y += h + gap
    y = 20 + (total - hr) / 2
    for i, r in enumerate(rows_r):
        h = h_of(r)
        nd = {"id": "r%d" % i, "kind": r[2], "text": "", "lines": [r[0]] + ([r[1]] if r[1] else []),
              "x": xr, "y": y, "w": W, "h": h, "dashed": r[3]}
        lay.nodes.append(nd)
        ny = y + h / 2
        mx = xc + W + 45
        lay.edges.append({"src": "c", "dst": nd["id"], "label": "", "dashed": r[3],
                          "pts": dedup([(xc + W, ccy), (mx, ccy), (mx, ny), (xr, ny)])})
        y += h + gap
    # 見出し
    lay.heads = [(xl + W / 2, "呼び出し元" if rows_l or entry_note else ""), (xr + W / 2, "呼び出し先" if rows_r else "")]
    if not rows_l:
        txt = entry_note or "(このソースの中からは呼ばれない)"
        nd = {"id": "l0", "kind": "note", "text": "", "lines": wrap(txt, W - 16), "x": xl,
              "y": ccy - 20, "w": W, "h": 40, "dashed": True}
        lay.nodes.append(nd)
        lay.edges.append({"src": "l0", "dst": "c", "label": "", "dashed": True,
                          "pts": [(xl + W, ccy), (xc, ccy)]})
        lay.heads[0] = (xl + W / 2, "呼び出し元")
    if not rows_r:
        nd = {"id": "r0", "kind": "note", "text": "", "lines": ["(ほかの関数を呼ばない)"], "x": xr,
              "y": ccy - 15, "w": W, "h": 30, "dashed": True}
        lay.nodes.append(nd)
        lay.heads[1] = (xr + W / 2, "呼び出し先")
    lay.max_x = xr + W
    return lay


# ---------------------------------------------------------------------------
# 状態遷移図の配置(記述の "states")
#
#   "states": {
#     "start": "最初の呼び出し",                         開始の箱の文字
#     "list": [
#       {"id": "H_START", "text": "説明", "wait": "待つもの",   wait があれば左に輪(BFM_INPROGRESS を返して留まる)
#        "next": [{"to": "H_X", "label": "条件"}, ...]},       省略すると次の状態へ 1 本。"to" は状態か "END"
#       ...],
#     "end": "BFM_OK を返す",                            終わりの箱の文字
#     "note": "失敗したとき…"                              右上の注記(省略可)
#   }
# 状態は list の順に縦に並べる。すぐ下の状態への遷移はまっすぐ下へ、それ以外(飛ばす・戻る・終わりへ)は
# 右の通路を通す。
# ---------------------------------------------------------------------------

ST_W = 330
ST_PORT_GAP = 16     # 状態の箱の右辺に付く線の点の間隔の下限(ラベル 1 行ぶん)


class StateError(Exception):
    pass


def layout_states(st):
    lay = Layout()
    items = st.get("list", [])
    if not items:
        raise StateError("list が空")
    ids = [s["id"] for s in items]
    if len(set(ids)) != len(ids):
        raise StateError("id が重なっている")
    index = {sid: i for i, sid in enumerate(ids)}
    x = 60
    y = 20
    start = {"id": "s_start", "kind": "start", "text": "", "lines": wrap(st.get("start", "開始"), ST_W - 40),
             "x": x + 40, "y": y, "w": ST_W - 80}
    start["h"] = len(start["lines"]) * LINE_H + 14
    lay.nodes.append(start)
    y += start["h"] + 30
    # 遷移を集める(箱の高さを、右辺に付く線の数に合わせるので先に)
    trans = []
    for i, s in enumerate(items):
        nxt = s.get("next")
        if nxt is None:
            nxt = [{"to": ids[i + 1] if i + 1 < len(ids) else "END"}]
        for t in nxt:
            to = t.get("to")
            if to != "END" and to not in index:
                raise StateError("%s の行き先 %s が無い" % (s["id"], to))
            trans.append((i, len(items) if to == "END" else index[to], t.get("label", "")))
    down = [(a, b, lab) for a, b, lab in trans if b == a + 1]
    side = [(a, b, lab) for a, b, lab in trans if b != a + 1]
    nport = {}
    for a, b, lab in side:
        nport[a] = nport.get(a, 0) + 1
        nport[b] = nport.get(b, 0) + 1
    boxes = []
    for i, s in enumerate(items):
        lines = [s["id"]] + wrap(s.get("text", ""), ST_W - 20)
        if s.get("wait"):
            lines += wrap("待つ: " + s["wait"], ST_W - 20)
        # 右辺の線の点どうしは ST_PORT_GAP 以上あける(ラベルが重ならないように)
        h = max(len(lines) * LINE_H + 12, (nport.get(i, 0) + 1) * ST_PORT_GAP)
        nd = {"id": "s%d" % i, "kind": "statew" if s.get("wait") else "state", "text": "", "lines": lines,
              "x": x, "y": y, "w": ST_W, "h": h, "head": True}
        lay.nodes.append(nd)
        boxes.append(nd)
        y += nd["h"] + 34
    end = {"id": "s_end", "kind": "end", "text": "", "lines": wrap(st.get("end", "終わり"), ST_W - 40),
           "x": x + 40, "y": y, "w": ST_W - 80}
    end["h"] = max(len(end["lines"]) * LINE_H + 14, (nport.get(len(items), 0) + 1) * ST_PORT_GAP)
    lay.nodes.append(end)
    # 開始 -> 最初の状態
    cx = x + ST_W / 2
    lay.edges.append({"src": "s_start", "dst": "s0", "label": "", "pts": [(cx, start["y"] + start["h"]), (cx, boxes[0]["y"])]})
    for a, b, lab in down:
        src = boxes[a]
        dst = boxes[b] if b < len(boxes) else end
        lay.edges.append({"src": src["id"], "dst": dst["id"], "label": "",
                          "pts": [(cx, src["y"] + src["h"]), (cx, dst["y"])]})
        if lab:
            lay.edges[-1]["label"] = lab
            lay.edges[-1]["lpos"] = (cx + 6, src["y"] + src["h"] + 14)
    # 右の通路: 各箱の右辺に、出る線と入る線の点を均等に配る
    ports = {}
    for k, (a, b, lab) in enumerate(side):
        ports.setdefault(a, []).append(("out", k))
        ports.setdefault(b, []).append(("in", k))
    py = {}
    for n, lst in ports.items():
        nd = boxes[n] if n < len(boxes) else end
        for j, key in enumerate(lst):
            py[key] = nd["y"] + nd["h"] * (j + 1) / (len(lst) + 1)
    lane0 = x + ST_W + 28
    # 長い遷移ほど外側の通路にする(線が交わりにくい)
    order = sorted(range(len(side)), key=lambda k: abs(side[k][1] - side[k][0]))
    for rank, k in enumerate(order):
        a, b, lab = side[k]
        src = boxes[a]
        dst = boxes[b] if b < len(boxes) else end
        lane = lane0 + rank * 16
        y0, y1 = py[("out", k)], py[("in", k)]
        e = {"src": src["id"], "dst": dst["id"], "label": lab,
             "pts": [(src["x"] + src["w"], y0), (lane, y0), (lane, y1), (dst["x"] + dst["w"], y1)]}
        if lab:
            e["lpos"] = (src["x"] + src["w"] + 4, y0 - 4)
        lay.edges.append(e)
    # 待つ状態の輪(左)
    for nd in boxes:
        if nd["kind"] == "statew":
            cy = nd["y"] + nd["h"] / 2
            lay.edges.append({"src": nd["id"], "dst": nd["id"], "label": "",
                              "pts": [(x, cy - 7), (x - 24, cy - 7), (x - 24, cy + 7), (x, cy + 7)]})
    lane_end = lane0 + len(side) * 16
    if st.get("note"):
        lines = wrap(st["note"], 260)
        lay.nodes.append({"id": "s_note", "kind": "note", "text": "", "lines": lines, "align": "left",
                          "x": lane_end + 30, "y": boxes[0]["y"], "w": 280, "h": len(lines) * LINE_H + 14})
    lay.max_x = lane_end
    return lay


# ---------------------------------------------------------------------------
# SVG と draw.io の XML
# ---------------------------------------------------------------------------

STYLE = {
    "start": "rounded=1;arcSize=50;whiteSpace=wrap;html=1;fillColor=#dae8fc;strokeColor=#6c8ebf;",
    "end": "rounded=1;arcSize=50;whiteSpace=wrap;html=1;fillColor=#dae8fc;strokeColor=#6c8ebf;",
    "return": "rounded=1;arcSize=50;whiteSpace=wrap;html=1;fillColor=#dae8fc;strokeColor=#6c8ebf;",
    "do": "rounded=0;whiteSpace=wrap;html=1;",
    "call": "shape=process;whiteSpace=wrap;html=1;backgroundOutline=1;size=0.06;fillColor=#fff2cc;strokeColor=#d6b656;",
    "if": "rhombus;whiteSpace=wrap;html=1;fillColor=#f5f5f5;",
    "loop": "shape=hexagon;perimeter=hexagonPerimeter2;whiteSpace=wrap;html=1;size=0.08;fillColor=#e1d5e7;strokeColor=#9673a6;",
    "label": "ellipse;whiteSpace=wrap;html=1;fillColor=#d5e8d4;strokeColor=#82b366;",
    "center": "rounded=1;whiteSpace=wrap;html=1;fillColor=#dae8fc;strokeColor=#6c8ebf;fontStyle=1;",
    "func": "rounded=1;whiteSpace=wrap;html=1;",
    "ext": "rounded=1;whiteSpace=wrap;html=1;fillColor=#f5f5f5;strokeColor=#999999;fontColor=#555555;",
    "note": "rounded=0;whiteSpace=wrap;html=1;dashed=1;strokeColor=#999999;fontColor=#555555;",
    # ConnectX の章の図(doc/spec/hw_figs.py)
    "grp": "rounded=0;whiteSpace=wrap;html=1;fillColor=#fafafa;strokeColor=#999999;verticalAlign=top;align=left;spacingLeft=6;fontStyle=1;",
    "sw": "rounded=1;whiteSpace=wrap;html=1;fillColor=#dae8fc;strokeColor=#6c8ebf;",
    "mem": "rounded=0;whiteSpace=wrap;html=1;fillColor=#d5e8d4;strokeColor=#82b366;",
    "pub": "rounded=0;whiteSpace=wrap;html=1;fillColor=#ffe6cc;strokeColor=#d79b00;",
    "reg": "rounded=0;whiteSpace=wrap;html=1;fillColor=#fff2cc;strokeColor=#d6b656;",
    "hw": "rounded=1;whiteSpace=wrap;html=1;fillColor=#f8cecc;strokeColor=#b85450;",
    # ラダーチャート: life = 縦の線(登場するものの時間軸)、phase = 段階の見出しの帯
    "life": "shape=line;direction=south;html=1;dashed=1;strokeColor=#999999;",
    "phase": "rounded=0;whiteSpace=wrap;html=1;fillColor=#eeeeee;strokeColor=none;align=left;spacingLeft=8;fontStyle=1;",
    # 状態遷移図: state = 状態、statew = 待つことのある状態
    "state": "rounded=1;whiteSpace=wrap;html=1;fillColor=#ffffff;strokeColor=#6c8ebf;",
    "statew": "rounded=1;whiteSpace=wrap;html=1;fillColor=#fff2cc;strokeColor=#d6b656;",
}
FILL = {"start": "#dae8fc", "end": "#dae8fc", "return": "#dae8fc", "do": "#ffffff", "call": "#fff2cc",
        "if": "#f5f5f5", "loop": "#e1d5e7", "label": "#d5e8d4", "center": "#dae8fc", "func": "#ffffff",
        "ext": "#f5f5f5", "note": "#ffffff",
        "grp": "#fafafa", "sw": "#dae8fc", "mem": "#d5e8d4", "pub": "#ffe6cc", "reg": "#fff2cc", "hw": "#f8cecc",
        "life": "none", "phase": "#eeeeee", "state": "#ffffff", "statew": "#fff2cc"}
STROKE = {"start": "#6c8ebf", "end": "#6c8ebf", "return": "#6c8ebf", "call": "#d6b656", "loop": "#9673a6",
          "label": "#82b366", "center": "#6c8ebf", "ext": "#999999", "note": "#999999",
          "grp": "#999999", "sw": "#6c8ebf", "mem": "#82b366", "pub": "#d79b00", "reg": "#d6b656", "hw": "#b85450",
          "life": "#999999", "phase": "none", "state": "#6c8ebf", "statew": "#d6b656"}


def svg_shape(nd):
    x, y, w, h = nd["x"], nd["y"], nd["w"], nd["h"]
    fill, stroke = FILL[nd["kind"]], STROKE.get(nd["kind"], "#000000")
    dash = ' stroke-dasharray="4 3"' if nd.get("dashed") or nd["kind"] == "note" else ""
    k = nd["kind"]
    a = 'fill="%s" stroke="%s"%s' % (fill, stroke, dash)
    if k == "life":
        return '<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" stroke-dasharray="4 3"/>' % (
            x + w / 2, y, x + w / 2, y + h, stroke)
    if k in ("start", "end", "return"):
        s = '<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" rx="%.1f" %s/>' % (x, y, w, h, min(h / 2, 17), a)
    elif k == "if":
        s = '<polygon points="%.1f,%.1f %.1f,%.1f %.1f,%.1f %.1f,%.1f" %s/>' % (
            x + w / 2, y, x + w, y + h / 2, x + w / 2, y + h, x, y + h / 2, a)
    elif k == "loop":
        d = w * 0.08
        s = '<polygon points="%.1f,%.1f %.1f,%.1f %.1f,%.1f %.1f,%.1f %.1f,%.1f %.1f,%.1f" %s/>' % (
            x + d, y, x + w - d, y, x + w, y + h / 2, x + w - d, y + h, x + d, y + h, x, y + h / 2, a)
    elif k == "label":
        s = '<ellipse cx="%.1f" cy="%.1f" rx="%.1f" ry="%.1f" %s/>' % (x + w / 2, y + h / 2, w / 2, h / 2, a)
    elif k == "call":
        d = w * 0.06
        s = ('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" %s/>' % (x, y, w, h, a) +
             '<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s"/>' % (x + d, y, x + d, y + h, stroke) +
             '<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s"/>' % (x + w - d, y, x + w - d, y + h, stroke))
    elif k in ("center", "func", "ext", "sw", "hw", "state", "statew"):
        s = '<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" rx="6" %s/>' % (x, y, w, h, a)
    else:
        s = '<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" %s/>' % (x, y, w, h, a)
    lines = nd["lines"]
    color = "#555555" if k in ("ext", "note") else "#000000"
    top = y + h / 2 - (len(lines) - 1) * LINE_H / 2
    if k == "grp":
        top = y + 12
    left = k in ("grp", "phase") or nd.get("align") == "left"
    tx, anchor = (x + 8, "start") if left else (x + w / 2, "middle")
    t = []
    for i, ln in enumerate(lines):
        weight = ' font-weight="bold"' if (k in ("center", "grp", "phase") and i == 0) or (nd.get("head") and i == 0) else ""
        size = FONT - 2 if (k in ("center", "func", "ext") and i > 0) else FONT
        t.append('<text x="%.1f" y="%.1f" font-size="%d" text-anchor="%s" dominant-baseline="central" '
                 'fill="%s"%s>%s</text>' % (tx, top + i * LINE_H, size, anchor, color, weight, xesc(ln)))
    return s + "".join(t)


def svg_edge(e):
    pts = e["pts"]
    dash = ' stroke-dasharray="5 4"' if e.get("dashed") else ""
    start = ' marker-start="url(#a)"' if e.get("both") else ""
    s = '<polyline points="%s" fill="none" stroke="#333333"%s marker-end="url(#a)"%s/>' % (
        " ".join("%.1f,%.1f" % p for p in pts), dash, start)
    if e.get("label") and e.get("lpos"):
        lx, ly = e["lpos"]
        for i, ln in enumerate(str(e["label"]).split("\n")):
            s += '<text x="%.1f" y="%.1f" font-size="%d" text-anchor="start" fill="#333333" stroke="#ffffff" stroke-width="3" paint-order="stroke">%s</text>' % (
                lx, ly + i * (LINE_H - 1), FONT - 1, xesc(ln))
    elif e.get("label"):
        (x0, y0), (x1, y1) = pts[0], pts[1]
        if abs(x0 - x1) < 0.5:   # 下へ出る
            lx, ly, anc = x0 + 5, y0 + 11, "start"
        else:                    # 横へ出る
            lx, ly, anc = x0 + (6 if x1 > x0 else -6), y0 - 5, "start" if x1 > x0 else "end"
        s += '<text x="%.1f" y="%.1f" font-size="%d" text-anchor="%s" fill="#333333" stroke="#ffffff" stroke-width="3" paint-order="stroke">%s</text>' % (
            lx, ly, FONT - 1, anc, xesc(e["label"]))
    return s


def mx_xml(lay, name):
    cells = ['<mxCell id="0"/>', '<mxCell id="1" parent="0"/>']
    byid = {}
    for nd in lay.nodes:
        byid[nd["id"]] = nd
        style = STYLE[nd["kind"]] + ("dashed=1;" if nd.get("dashed") else "")
        if nd.get("align") == "left":
            style += "align=left;spacingLeft=8;"
        if nd["kind"] in ("center", "func", "ext"):
            val = html.escape(nd["lines"][0]) + "".join(
                '<br><font style="font-size:10px">%s</font>' % html.escape(l) for l in nd["lines"][1:])
        else:
            val = "<br>".join(html.escape(l) for l in nd["lines"])
        cells.append('<mxCell id="%s" value="%s" style="%s" vertex="1" parent="1">'
                     '<mxGeometry x="%.1f" y="%.1f" width="%.1f" height="%.1f" as="geometry"/></mxCell>' % (
                         nd["id"], html.escape(val, quote=True), style, nd["x"], nd["y"], nd["w"], nd["h"]))
    for i, e in enumerate(lay.edges):
        s, t = byid[e["src"]], byid[e["dst"]]
        (sx, sy), (ex, ey) = e["pts"][0], e["pts"][-1]
        style = ("edgeStyle=none;html=1;rounded=0;endArrow=block;endFill=1;exitX=%.4f;exitY=%.4f;exitDx=0;exitDy=0;"
                 "exitPerimeter=0;entryX=%.4f;entryY=%.4f;entryDx=0;entryDy=0;entryPerimeter=0;%s%s" % (
                     (sx - s["x"]) / s["w"], (sy - s["y"]) / s["h"], (ex - t["x"]) / t["w"], (ey - t["y"]) / t["h"],
                     "dashed=1;" if e.get("dashed") else "",
                     "startArrow=block;startFill=1;" if e.get("both") else ""))
        mids = "".join('<mxPoint x="%.1f" y="%.1f"/>' % p for p in e["pts"][1:-1])
        cells.append('<mxCell id="e%d" value="%s" style="%s" edge="1" parent="1" source="%s" target="%s">'
                     '<mxGeometry relative="1" as="geometry"><Array as="points">%s</Array></mxGeometry></mxCell>' % (
                         i, html.escape(e.get("label", "").replace("\n", "<br>"), quote=True), style, e["src"],
                         e["dst"], mids))
    for i, (hx, txt) in enumerate(getattr(lay, "heads", [])):
        if txt:
            cells.append('<mxCell id="h%d" value="%s" style="text;html=1;align=center;fontStyle=1;" vertex="1" '
                         'parent="1"><mxGeometry x="%.1f" y="0" width="160" height="18" as="geometry"/></mxCell>' % (
                             i, html.escape(txt), hx - 80))
    model = ('<mxGraphModel dx="800" dy="600" grid="0" gridSize="10" guides="1" tooltips="1" connect="1" arrows="1" '
             'fold="1" page="0" pageScale="1" math="0" shadow="0"><root>%s</root></mxGraphModel>' % "".join(cells))
    return ('<mxfile host="bfmem-gen" type="device"><diagram id="%s" name="%s">%s</diagram></mxfile>' % (
        uuid.uuid5(uuid.NAMESPACE_URL, name).hex[:20], html.escape(name), model))


def write_drawio_svg(lay, path, name):
    W = max(max(nd["x"] + nd["w"] for nd in lay.nodes),
            max((max(p[0] for p in e["pts"]) for e in lay.edges), default=0)) + 30
    H = max(max(nd["y"] + nd["h"] for nd in lay.nodes),
            max((max(p[1] for p in e["pts"]) for e in lay.edges), default=0)) + 20
    body = ['<defs><marker id="a" viewBox="0 0 10 10" refX="10" refY="5" markerWidth="8" markerHeight="8" '
            'orient="auto-start-reverse"><path d="M0,0 L10,5 L0,10 z" fill="#333333"/></marker></defs>',
            '<rect x="0" y="0" width="%.0f" height="%.0f" fill="#ffffff"/>' % (W, H)]
    for hx, txt in getattr(lay, "heads", []):
        if txt:
            body.append('<text x="%.1f" y="13" font-size="12" font-weight="bold" text-anchor="middle">%s</text>' % (
                hx, xesc(txt)))
    back = ("grp", "phase", "life")   # 線より先に描く(線と上に乗る箱を隠さない)
    body += [svg_shape(nd) for nd in lay.nodes if nd["kind"] in back]
    body += [svg_edge(e) for e in lay.edges]
    body += [svg_shape(nd) for nd in lay.nodes if nd["kind"] not in back]
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" version="1.1" width="%.0f" height="%.0f" viewBox="0 0 %.0f %.0f" '
           'font-family="Noto Sans CJK JP, Meiryo, sans-serif" content="%s">%s</svg>\n' % (
               W, H, W, H, html.escape(mx_xml(lay, name), quote=True), "".join(body)))
    with open(path, "w", encoding="utf-8") as fp:
        fp.write(svg)


# ---------------------------------------------------------------------------
# 記述の読み込みと検査
# ---------------------------------------------------------------------------

REQUIRED = ["func", "purpose", "summary", "args", "ret", "pre", "notes", "flow"]


def load_desc():
    descs = {}
    errs = []
    for fn in sorted(os.listdir(DESC)):
        if not fn.endswith(".json"):
            continue
        try:
            d = json.load(open(os.path.join(DESC, fn), encoding="utf-8"))
        except Exception as ex:
            errs.append("%s: JSON として読めない: %s" % (fn, ex))
            continue
        rel = d.get("file")
        if not rel:
            errs.append("%s: file が無い" % fn)
            continue
        descs[rel] = d
    return descs, errs


def slug(rel, name):
    # 区切りは "-"("__" にすると、同じ段落に 2 つのリンクが並んだとき AsciiDoc が強調の印と読む)
    return re.sub(r"[^A-Za-z0-9]+", "_", rel.rsplit(".", 1)[0]) + "-" + name


def fslug(f):
    """図のファイル名と節のアンカー。同じファイルに同じ名前の定義が 2 つある(#if の両側)ときは行番号を足す。"""
    return slug(f["file"], f["name"]) + ("_L%d" % f["line"] if f.get("dup") else "")


def check(allf, descs, partial=False):
    errs = []
    files = {rel for rel, _ in FILES}
    hdr = open(os.path.join(ROOT, ASM_HDR), encoding="utf-8").read()
    for nm in asm_funcs():
        if not re.search(r"\b%s\s*\([^;]*\);" % nm, hdr):
            errs.append("%s:%s: %s に宣言が無い" % (ASM_SRC, nm, ASM_HDR))
    for rel in files:
        if rel not in descs and not partial:
            errs.append("%s: 記述のファイルが無い" % rel)
    for rel, d in descs.items():
        if rel not in files:
            errs.append("%s: 対象外のファイル" % rel)
            continue
        if not d.get("summary"):
            errs.append("%s: ファイルの summary が無い" % rel)
        srcf = {f["name"]: f for f in allf if f["file"] == rel}
        got = {}
        for e in d.get("functions", []):
            miss = [k for k in REQUIRED if k not in e]
            if miss:
                errs.append("%s:%s: 項目が足りない %s" % (rel, e.get("func"), miss))
                continue
            extra = set(e) - set(REQUIRED) - {"indirect", "entry_note", "states"}
            if extra:
                errs.append("%s:%s: 使えない項目 %s" % (rel, e["func"], sorted(extra)))
            got[e["func"]] = e
        for nm in srcf:
            if nm not in got:
                errs.append("%s:%s: 記述が無い(ソースにある関数)" % (rel, nm))
        for nm, e in got.items():
            if nm not in srcf:
                errs.append("%s:%s: ソースに無い関数の記述" % (rel, nm))
                continue
            pn = [p[1] for p in srcf[nm]["params"]]
            if not isinstance(e["args"], dict):
                errs.append("%s:%s: args は {名前: 意味} で書く" % (rel, nm))
            elif list(e["args"]) != pn:
                errs.append("%s:%s: 引数の名前が違う。ソース %s / 記述 %s" % (rel, nm, pn, list(e["args"])))
            for k in ("purpose", "summary", "ret", "pre", "notes"):
                if not isinstance(e[k], str) or not e[k].strip():
                    errs.append("%s:%s: %s が空" % (rel, nm, k))
            try:
                layout_flow(nm, e["flow"])
            except FlowError as ex:
                errs.append("%s:%s: フロー: %s" % (rel, nm, ex))
            if "states" in e:
                try:
                    layout_states(e["states"])
                except (StateError, KeyError) as ex:
                    errs.append("%s:%s: 状態遷移図: %s" % (rel, nm, ex))
            for ind in e.get("indirect", []):
                if not any(f["name"] == ind for f in allf):
                    errs.append("%s:%s: indirect の %s がソースに無い" % (rel, nm, ind))
    return errs


# ---------------------------------------------------------------------------
# AsciiDoc
# ---------------------------------------------------------------------------

def a_esc(s):
    """表のセルに入れる文字列(| を逃がす)。`...` はそのまま等幅になる。"""
    return str(s).replace("|", "\\|")


def header_api(rel):
    """ヘッダの関数の宣言を、直前のコメントと「---- 見出し ----」の組分けと一緒に取り出す。
    戻り値: [(組の見出し, [(関数名, 説明), ...]), ...]。static inline の関数とマクロは入れない。
    コメントの無い宣言(直前の宣言と組のもの)は説明を空にする(呼び出し側が記述から補う)。"""
    lines = open(os.path.join(ROOT, rel), encoding="utf-8").read().split("\n")
    groups, comment, decl, i, depth = [], None, None, 0, 0
    while i < len(lines):
        t = lines[i].strip()
        code = re.sub(r"/\*.*?\*/", "", t)
        if depth > 0 or (decl is None and "{" in code):
            # 関数の本体(static inline など)は飛ばす
            depth += code.count("{") - code.count("}")
            comment = None
            i += 1
            continue
        if t.startswith("/*"):
            buf = [t]
            while "*/" not in buf[-1] and i + 1 < len(lines):
                i += 1
                buf.append(lines[i].strip())
            text = " ".join(x.strip("/* ").strip() for x in buf).strip()
            # 見出しは 1 行目の「---- 見出し ----」(続けて説明の行があってもよい)
            m = re.match(r"^/\*\s*-{2,}\s*(.+?)\s*-{2,}", buf[0])
            if m:
                groups.append((m.group(1), []))
                comment = None
            else:
                comment = text
        elif decl is not None or (t and not t.startswith(("#", "static", "typedef", "}", "struct")) and "(" in t):
            decl = (decl or "") + " " + t
            if ";" in t:
                m = re.search(r"(\w+)\s*\(", decl)
                if m and groups:
                    groups[-1][1].append((m.group(1), comment or ""))
                decl, comment = None, None
        elif not t:
            comment = None if decl is None else comment
        i += 1
    return [g for g in groups if g[1]]


def api_text(s):
    """API の一覧の説明: 識別子と関数名を等幅にし、表の区切りを逃がす。すでに `...` の中はそのまま。"""
    def mark(m):
        w = m.group(0)
        return "`%s`" % w if ("_" in w or w.endswith("()") or w.startswith("*")) else w
    parts = s.split("`")
    for k in range(0, len(parts), 2):          # 偶数番目 = 逆引用符の外
        parts[k] = re.sub(r"\*?\b[A-Za-z_]\w*\*?(?:\(\))?", mark, parts[k])
    return a_esc("`".join(parts))


def api_section(allf, descs):
    """仕様書の最初の章: API の一覧(アプリケーション向けと移植層)と、各関数の節へのリンク。"""
    by = {}
    for f in allf:
        by.setdefault(f["name"], []).append(f)
    summ = {}
    for rel, d in descs.items():
        for e in d.get("functions", []):
            summ[(rel, e["func"])] = e.get("purpose", "")

    out = ["\n== API 一覧\n",
           "\nbfmem の関数のうち、外から使うもの。関数名を押すと、その関数の仕様の節へ飛ぶ。\n"
           "説明は各関数の節の「目的」と同じ(何のための関数か)。\n"]
    # アプリケーション向け
    out.append("\n=== アプリケーションが使う関数(`include/bfm.h`)\n\n"
               "使い方の順: `bfm_run()` が `BFM_OK` を返すまで呼ぶ → `bfm_conn()` で接続を取り `bfm_write()` など → "
               "`bfm_shutdown()`。`bfm_run()` は使える後もときどき呼び、切れた接続は `bfm_reconnect()` で張り直す。\n\n"
               "[cols=\"3,7\",options=\"header\"]\n|===\n|関数 |説明\n")
    for title, items in header_api("include/bfm.h"):
        out.append("2+h|%s\n" % a_esc(title))
        for name, text in items:
            defs = [f for f in by.get(name, []) if f["file"].startswith("src/")]
            # 関数名に引数の名前を添える
            sig = "%s(%s)" % (name, ", ".join(p[1] for p in defs[0]["params"])) if defs else name + "()"
            link = "<<%s,`%s`>>" % (fslug(defs[0]), sig) if defs else "`%s`" % sig
            if defs and summ.get((defs[0]["file"], name)):
                text = summ[(defs[0]["file"], name)]     # 説明は記述の「目的」
            out.append("|%s |%s\n" % (link, api_text(text)))
    out.append("|===\n")
    # 移植層
    out.append("\n=== 移植層が実装する関数(`include/bfm_port.h`)\n\n"
               "移植するときに作る関数。ライブラリの本体はこれだけを通して OS(Operating System の略) に触れる。"
               "Linux 版(`port/linux_vfio/port_linux.c`)と VxWorks(Wind River 社のリアルタイム OS。bfmem の本番の環境) 版(`port/vxworks/port_vxworks.c`)の節へ飛べる。\n\n"
               "[cols=\"3,1,1,6\",options=\"header\"]\n|===\n|関数 |Linux |VxWorks |説明\n")
    for title, items in header_api("include/bfm_port.h"):
        for name, text in items:
            impls = []   # 実装ごとに別の列にする(1 つのセルに 2 つ並べると、アンカーの __ が強調の印と読まれる)
            for rel in ("port/linux_vfio/port_linux.c", "port/vxworks/port_vxworks.c"):
                fs = [f for f in by.get(name, []) if f["file"] == rel]
                impls.append("<<%s,節へ>>" % fslug(fs[0]) if fs else "-")
            if summ.get(("port/linux_vfio/port_linux.c", name)):
                text = summ[("port/linux_vfio/port_linux.c", name)]     # 説明は記述の「目的」
            fs = [f for f in by.get(name, []) if f["file"] == "port/linux_vfio/port_linux.c"]
            sig = "%s(%s)" % (name, ", ".join(p[1] for p in fs[0]["params"])) if fs else name + "()"
            out.append("|`%s` |%s |%s |%s\n" % (sig, impls[0], impls[1], api_text(text)))
    out.append("|===\n")
    return "".join(out)


PORT_LABEL = {"port/linux_vfio/port_linux.c": "Linux 版", "port/vxworks/port_vxworks.c": "VxWorks 版"}


def used_functions(f, e):
    """表の「使用関数」の欄: この関数が呼ぶ関数を、呼ぶ順に並べる(ソースの解析と同じもの)。
    このソースの関数は節へのリンク。移植層のように実装が 2 つあるものは両方へ、外部の関数・マクロは名前だけ。"""
    order, targets, kinds = [], {}, {}
    for nm, t, kind in f["callees"]:
        if nm not in targets:
            order.append(nm)
            targets[nm], kinds[nm] = [], kind
        if t is not None:
            targets[nm].append(t)
    items = []
    for nm in order:
        ts = targets[nm]
        if len(ts) == 1:
            items.append("<<%s,`%s()`>>" % (fslug(ts[0]), nm))
        elif ts:
            impls = "・".join("<<%s,%s>>" % (fslug(t), PORT_LABEL.get(t["file"], t["file"])) for t in ts)
            items.append("`%s()`(%s)" % (nm, impls))
        elif kinds[nm] == "macro":
            items.append("`%s()`(マクロ)" % nm)
        elif kinds[nm] == "asm":
            items.append("<<asm-%s,`%s()`>>(アセンブラ)" % (nm, nm))
        else:
            items.append("`%s()`(外部)" % nm)
    for nm in e.get("indirect", []):
        items.append("`%s()`(関数ポインタ経由)" % nm)
    if not items:
        return "なし"
    return "\n".join("* %s" % x for x in items)


def asm_section():
    """アセンブラの関数の表(宣言と説明はヘッダの宣言と直前のコメント)。"""
    hdr = open(os.path.join(ROOT, ASM_HDR), encoding="utf-8").read()
    notes = {nm: c for _, fs in header_api(ASM_HDR) for nm, c in fs}
    out = ["\n=== アセンブラの関数(`%s`)\n\n" % ASM_SRC,
           "命令 1 つずつを包んだ関数。宣言は `%s`。呼び出し規約は System V AMD64"
           "(UNIX 系の OS が x86-64 で使う、関数の呼び出しの決まり。引数は edi / rdi・esi / rsi・rdx の順、戻り値は rax)。フロー図と関係図は無い。\n\n" % ASM_HDR,
           '[cols="2,3,4",options="autowidth"]\n.アセンブラの関数\n|===\n|関数 |宣言 |処理内容\n']
    for nm in asm_funcs():
        m = re.search(r"^([^\n;]*\b%s\s*\([^;]*\));" % nm, hdr, re.M)
        decl = " ".join(m.group(1).split()) if m else ""
        out.append("|[[asm-%s]]`%s()` |`%s` |%s\n" % (nm, nm, a_esc(decl), api_text(notes.get(nm, ""))))
    out.append("|===\n")
    return "".join(out)


def write_adoc(allf, descs):
    out = []
    out.append("""= bfmem 関数仕様書
:toc: left
:toclevels: 3
:sectnums:
:sectnumlevels: 3
:data-uri:
:imagesdir: images
:table-caption: 表
:figure-caption: 図
:toc-title: 目次

bfmem は、ConnectX(NVIDIA(旧 Mellanox)の高速ネットワークカードの製品群)の BlueFlame(カードへの指示を、
メモリに置かずに 1 回の書き込みでカードへ直接届ける仕組み)を使って、ノード間のメモリへ write / read / atomic を出すライブラリ。
この文書は、そのすべてのソースファイルの全関数の仕様。最初の章が API(Application Programming Interface の略。
ライブラリを外から使うための関数の決まり)の一覧で、その後はソースファイルごとに章を、
関数ごとに節を分ける。

[discrete]
=== ソースの入手

ソースは GitHub の公開リポジトリ https://github.com/hf355051012-ai/bfmem に置いてある(ブランチは `master`。認証は要らない)。
初めて取るときは clone する。

[source,bash]
----
git clone https://github.com/hf355051012-ai/bfmem.git
cd bfmem
----

2 回目からは、そのフォルダの中で pull して最新にする。

[source,bash]
----
git pull
----

git を使えない機械では、https://github.com/hf355051012-ai/bfmem/archive/refs/heads/master.zip から ZIP でも取れる。
ビルドは `make`(手順は `README.md`)。この仕様書は `doc/spec/gen.py` が作る(公開の版は https://hf355051012-ai.github.io/bfmem/spec.html)。
""")
    out.append(api_section(allf, descs))
    out.append("""
== この文書の読み方

* 各関数の節には、*表*(関数名・処理内容・引数・戻り値・前提条件・注意事項・使用関数)、*フロー図*、*関係図* を置く。
** *使用関数* は、その関数が呼ぶ関数を呼ぶ順に並べたもの(ソースの解析から作る。関係図の右側と同じ)。
   このソースの関数は名前を押すとその節へ飛ぶ。移植層の関数は Linux 版・VxWorks 版のそれぞれへ飛べる。
   (外部)は C の標準ライブラリ・OS の関数、(マクロ)はバリアなどのマクロ、
   (アセンブラ)は `port/x86/bfm_x86_asm.S` の関数(名前を押すと `port/x86/bfm_x86.c` の章のアセンブラの関数の表へ飛ぶ)。
* *フロー図* はソースの制御の流れ(if・ループ・break・continue・goto・return)をそのまま写したもの。
** 角の丸い箱 = 開始・終了・戻る(戻り値)、四角 = 処理、両側に線のある箱 = このソースの関数の呼び出し、
   ひし形 = 判断(下へ「はい」、右へ「いいえ」)、六角形 = 終わりの条件を持たない繰り返し、緑の楕円 = goto の行き先。
** ループのひし形から下が繰り返す本体。本体の終わりからは左側の線でひし形へ戻る。
** switch と else if の連なりは梯子の形に描く: 判断のひし形を縦に並べ、*当てはまれば右(「はい」)* へ進んで
   その処理、当てはまらなければ下(「いいえ」)の判断へ。各処理の終わりは右端の線でまとまって下へ続く。
   どれにも当てはまらないときの処理(switch の default・最後の else)は、左の列のいちばん下。
* *状態遷移図* は、待たずに進める関数(呼ぶたびに先へ進み、待つところで `BFM_INPROGRESS` を返すもの)にだけ置く。
  呼び出しをまたいで覚えている状態と、その移り方を描いたもの(`doc/spec/desc/*.json` の `states` から作る。ソースとの突き合わせは人が行う)。
** 箱が 1 つの状態(上の太字がソースの名前)。下へ並んだ順が普通の進み方で、すぐ下の状態へはまっすぐ下へ、
   それ以外(飛ばす・戻る・終わりへ)は右の線で移る。線の横の字は移る条件。
** 黄色の箱と左の輪 = 待つことのある状態。待つものがそろうまで、呼ばれるたびに `BFM_INPROGRESS` を返してその状態に留まる。
** 1 回の呼び出しで、待つところに当たるまでは状態を続けて進める。
* *関係図* は、左がこの関数を呼ぶ関数、右がこの関数が呼ぶ関数。ソースを解析して作った。
** 白 = このソースの関数(下の小さい字は定義しているファイル)、灰色 = 外部の関数(C の標準ライブラリ・OS・コンパイラ組み込み)・マクロ・アセンブラの関数、
   破線 = 関数ポインタ経由・OS から呼ばれるもの。
** `BFM_LOG()` / `BFM_DBG()` は `bfm_port_log()` の呼び出しとして数える。
** 移植層(`bfm_port_*`)は Linux 版と VxWorks 版の 2 つの実装がある。ライブラリの関数の関係図には両方を出す(下の小さい字のファイル名で見分ける)。
* 図はすべて draw.io の「編集できる SVG(Scalable Vector Graphics の略。拡大しても崩れない図のファイルの形式)」(`images/*.drawio.svg`)。そのまま表示でき、draw.io で開くと編集できる。
* この文書と図は `doc/spec/gen.py` で、ソースと `doc/spec/desc/*.json` から作る。ソースを直したら作り直すこと。
""")
    out.append("\n" + open(os.path.join(SPEC, "connectx.adoc"), encoding="utf-8").read())
    for rel, _ in FILES:
        if rel not in descs:
            continue
        d = descs[rel]
        out.append("\n== `%s`\n\n%s\n" % (rel, d["summary"].strip()))
        if rel == ASM_CHAPTER:
            out.append(asm_section())
        fs = sorted([f for f in allf if f["file"] == rel], key=lambda f: f["line"])
        dmap = {e["func"]: e for e in d["functions"]}
        for f in fs:
            e = dmap[f["name"]]
            sl = fslug(f)
            dup = "(%d 行目の定義)" % f["line"] if f.get("dup") else ""
            out.append("\n[[%s]]\n=== `%s()`%s\n" % (sl, f["name"], dup))
            out.append('[cols="1,5",options="autowidth"]\n.%s()\n|===\n' % f["name"])
            out.append("|関数名 |`%s`(`%s` %d 行目)\n" % (f["name"], rel, f["line"]))
            out.append("|宣言 |`%s`\n" % a_esc(f["decl"]))
            out.append("|目的 a|%s\n" % e["purpose"].strip())
            out.append("|処理内容 a|%s\n" % e["summary"].strip())
            if f["params"]:
                rows = "".join("!`%s` !`%s` !%s\n" % (a_esc(t).replace("!", "\\!"), n, e["args"][n].replace("!", "\\!"))
                               for t, n in f["params"])
                out.append('|引数 a|\n[cols="2,1,4"]\n!===\n!型 !名称 !意味\n%s!===\n' % rows)
            else:
                out.append("|引数 |なし\n")
            out.append("|戻り値 a|%s\n" % e["ret"].strip())
            out.append("|前提条件 a|%s\n" % e["pre"].strip())
            out.append("|注意事項 a|%s\n" % e["notes"].strip())
            out.append("|使用関数 a|%s\n" % used_functions(f, e))
            out.append("|===\n")
            if "states" in e:
                out.append("\n.%s() の状態遷移図\nimage::state_%s.drawio.svg[%s() の状態遷移図]\n" % (
                    f["name"], sl, f["name"]))
            out.append("\n.%s() のフロー図\nimage::flow_%s.drawio.svg[%s() のフロー図]\n" % (f["name"], sl, f["name"]))
            out.append("\n.%s() の関係図\nimage::call_%s.drawio.svg[%s() の関係図]\n" % (f["name"], sl, f["name"]))
    out.append(perf_chapter())
    # 付録(手書き。最後の章の後に置く)
    out.append("\n" + open(os.path.join(SPEC, "appendix_peg.adoc"), encoding="utf-8").read())
    with open(os.path.join(SPEC, "bfmem_spec.adoc"), "w", encoding="utf-8") as fp:
        fp.write("".join(out))


# ---------------------------------------------------------------------------
# 性能の章(doc/spec/perf.json から。perf.json は doc/spec/perf_import.py が bfmem_test perf のログから作る)
# ---------------------------------------------------------------------------

PERF_JSON = os.path.join(SPEC, "perf.json")
PERF_ITEMS = ["bfm_write_post", "bfm_read", "bfm_read_async", "bfm_cas", "bfm_faa", "bfm_dif_write", "bfm_dif_read"]
PERF_COLORS = ["#4e79a7", "#f28e2b"]          # ノード 0 / 1 の棒の色


def perf_load():
    if not os.path.exists(PERF_JSON):
        return None
    with open(PERF_JSON, encoding="utf-8") as fp:
        return json.load(fp)


def perf_size_label(item, size):
    if item.startswith("bfm_dif_"):
        return "%d ブロック(%s)" % (size, perf_bytes(size * 512))
    return perf_bytes(size)


def perf_bytes(n):
    return "%dkB" % (n // 1024) if n >= 1024 and n % 1024 == 0 else "%dB" % n


def perf_rows(pd):
    """(項目, 長さ) の並び(測った順。対象外も含む)と、(ノード, 項目, 長さ, コア) -> 結果 の辞書。"""
    keys, res = [], {}
    for ni, node in enumerate(pd["nodes"]):
        for r in node["results"]:
            k = (r["item"], r["size"])
            if k not in keys:
                keys.append(k)
            res[(ni, r["item"], r["size"], r["cores"])] = r
    keys.sort(key=lambda k: (PERF_ITEMS.index(k[0]) if k[0] in PERF_ITEMS else 99, k[1]))
    return keys, res


def perf_table(pd, title, field, fmt, unit_note):
    keys, res = perf_rows(pd)
    cores = pd["cores"]
    n0, n1 = pd["nodes"][0]["name"], pd["nodes"][1]["name"]
    cols = "3,2," + ",".join(["1"] * (2 * len(cores)))
    head = "|項目 |長さ " + "".join("|%s %d コア " % (n0, c) for c in cores) + "".join("|%s %d コア " % (n1, c) for c in cores)
    out = ['\n.%s(%s)\n[cols="%s",options="header"]\n|===\n%s\n' % (title, unit_note, cols, head)]
    for item, size in keys:
        cells = []
        for ni in (0, 1):
            for c in cores:
                r = res.get((ni, item, size, c))
                cells.append("—" if r is None or r.get("skip") else fmt(r[field]))
        out.append("|`%s` |%s %s\n" % (item, perf_size_label(item, size), "".join("|%s " % x for x in cells)))
    out.append("|===\n")
    return "".join(out)


def perf_chart_svg(pd, item):
    """項目 item の MB/s の横棒グラフ(長さ x コアの行ごとに、ノード 0 / 1 の棒を 2 本)。"""
    keys, res = perf_rows(pd)
    sizes = [s for it, s in keys if it == item]
    cores = pd["cores"]
    names = [n["name"] for n in pd["nodes"]]
    vmax = max([res[(ni, item, s, c)]["mbps"] for ni in (0, 1) for s in sizes for c in cores
                if (ni, item, s, c) in res and not res[(ni, item, s, c)].get("skip")] or [1])
    BW, BH, GAP, TOP = 520, 9, 6, 44
    # 左のラベル(長さ・コアの数)が収まる幅(tw() は 12px の字の幅。ラベルは 11px)
    LW = int(max(tw("%s %d コア" % (perf_size_label(item, s), c)) for s in sizes for c in cores) * 11 / 12) + 24
    rows = []
    y = TOP
    for s in sizes:
        for c in cores:
            rows.append((s, c, y))
            y += 2 * BH + GAP
        y += 8
    W, H = LW + BW + 110, y + 10
    o = ['<svg xmlns="http://www.w3.org/2000/svg" version="1.1" width="%d" height="%d" viewBox="0 0 %d %d" '
         'font-family="Noto Sans CJK JP, Meiryo, sans-serif">' % (W, H, W, H),
         '<rect x="0" y="0" width="%d" height="%d" fill="#ffffff"/>' % (W, H),
         '<text x="10" y="18" font-size="13" font-weight="bold">%s の MB/s(両方向に同時に打ったときの、各ノードが打った分)</text>'
         % xesc(item)]
    for ni, nm in enumerate(names):
        lx = LW + ni * 200
        o.append('<rect x="%d" y="26" width="12" height="10" fill="%s"/>' % (lx, PERF_COLORS[ni]))
        o.append('<text x="%d" y="35" font-size="11">%s が打つ</text>' % (lx + 16, xesc(nm)))
    prev = None
    for s, c, yy in rows:
        if s != prev:
            o.append('<line x1="%d" y1="%d" x2="%d" y2="%d" stroke="#dddddd"/>' % (10, yy - 4, W - 10, yy - 4))
            prev = s
        o.append('<text x="%d" y="%d" font-size="11" text-anchor="end">%s %d コア</text>' % (
            LW - 8, yy + BH + 4, xesc(perf_size_label(item, s)), c))
        for ni in (0, 1):
            r = res.get((ni, item, s, c))
            by = yy + ni * BH
            if r is None or r.get("skip"):
                o.append('<text x="%d" y="%d" font-size="10" fill="#777777">対象外</text>' % (LW + 4, by + BH - 1))
                continue
            w = BW * r["mbps"] / vmax if vmax > 0 else 0
            o.append('<rect x="%d" y="%d" width="%.1f" height="%d" fill="%s"/>' % (LW, by, max(w, 0.5), BH - 1,
                                                                                  PERF_COLORS[ni]))
            o.append('<text x="%.1f" y="%d" font-size="10" fill="#333333">%s</text>' % (
                LW + max(w, 0.5) + 4, by + BH - 1, perf_mbps(r["mbps"])))
    o.append('<line x1="%d" y1="%d" x2="%d" y2="%d" stroke="#333333"/>' % (LW, TOP - 4, LW, H - 10))
    o.append("</svg>\n")
    return "".join(o)


def perf_mbps(v):
    return "%.0f" % v if v >= 100 else "%.1f" % v if v >= 1 else "%.2f" % v


def perf_charts(pd):
    """横棒グラフを images/perf_*.svg に書く。戻り値: 書いた数。"""
    for fn in os.listdir(IMG):
        if fn.startswith("perf_") and fn.endswith(".svg"):
            os.remove(os.path.join(IMG, fn))
    keys, _ = perf_rows(pd)
    items = [it for it in PERF_ITEMS if any(k[0] == it for k in keys)]
    for it in items:
        with open(os.path.join(IMG, "perf_%s.svg" % it), "w", encoding="utf-8") as fp:
            fp.write(perf_chart_svg(pd, it))
    return len(items)


def perf_chapter():
    pd = perf_load()
    if pd is None:
        return ""
    keys, _ = perf_rows(pd)
    items = [it for it in PERF_ITEMS if any(k[0] == it for k in keys)]
    out = ["\n[[perf]]\n== 性能(実機の測定)\n\n%s\n" % pd["intro"].strip()]
    out.append("\n=== 測定の条件\n\n%s\n" % pd["conditions"].strip())
    out.append("\n=== IOPS\n\n各ノードが打った回数 / 秒(打ったスレッドの合計)。\n")
    out.append(perf_table(pd, "IOPS", "iops", lambda v: "{:,.0f}".format(v), "回 / 秒"))
    out.append("\n=== MB/s\n\n各ノードが運んだデータ(IOPS × 長さ。DIF はデータ 512 バイト × ブロックの数で、PI を数えない)。\n")
    out.append(perf_table(pd, "MB/s", "mbps", perf_mbps, "10^6^ バイト / 秒"))
    for it in items:
        out.append("\n.%s の MB/s\nimage::perf_%s.svg[%s の MB/s]\n" % (it, it, it))
    out.append("\n=== 平均レイテンシ\n\n%s\n" % pd["latency_note"].strip())
    out.append(perf_table(pd, "平均レイテンシ", "lat_ns", lambda v: "%.2f" % (v / 1000.0), "µs"))
    if pd.get("notes"):
        out.append("\n=== 結果から読めること\n\n%s\n" % pd["notes"].strip())
    return "".join(out)


def main():
    allf = build_graph()
    if "--list" in sys.argv:   # --list [ファイル]: 解析した関数・引数・呼び出し先を出す(記述を書くときの手がかり)
        want = [a for a in sys.argv[1:] if not a.startswith("--")]
        for f in allf:
            if want and f["file"] not in want:
                continue
            print("%s:%d %s(%s)" % (f["file"], f["line"], f["name"], ", ".join(n for _, n in f["params"])))
            print("    呼ぶ: %s" % ", ".join(nm for nm, _, _ in f["callees"]))
            print("    呼ばれる: %s" % ", ".join(sorted({c["name"] for c, _ in f["callers"]})))
        return
    descs, errs = load_desc()
    # 関数ポインタ経由の呼び出し(記述の indirect)を関係図に足す
    by_name = {}
    for f in allf:
        by_name.setdefault(f["name"], []).append(f)
    extra_callers = {}
    for rel, d in descs.items():
        for e in d.get("functions", []):
            for ind in e.get("indirect", []):
                for t in by_name.get(ind, []):
                    extra_callers.setdefault(t["id"], []).append(("%s()" % e["func"], "indirect"))
    partial = "--partial" in sys.argv   # 記述のあるファイルだけを検査して作る(書いている途中の確認用)
    errs += check(allf, descs, partial)
    if errs:
        print("\n".join(errs))
        print("NG: %d 件" % len(errs))
        sys.exit(1)
    figs = hw_figs.build(sys.modules[__name__])   # ConnectX の章の図(作れるかも検査する)
    if "--check" in sys.argv:
        print("OK: %d 関数、ConnectX の章の図 %d 枚" % (len(allf), len(figs)))
        return
    os.makedirs(IMG, exist_ok=True)
    for fn in os.listdir(IMG):
        if fn.endswith(".drawio.svg"):
            os.remove(os.path.join(IMG, fn))
    nstate = 0
    for f in allf:
        if f["file"] not in descs:
            continue
        e = {x["func"]: x for x in descs[f["file"]]["functions"]}[f["name"]]
        sl = fslug(f)
        write_drawio_svg(layout_flow(f["name"], e["flow"]), os.path.join(IMG, "flow_%s.drawio.svg" % sl),
                         "%s フロー" % f["name"])
        if "states" in e:
            nstate += 1
            write_drawio_svg(layout_states(e["states"]), os.path.join(IMG, "state_%s.drawio.svg" % sl),
                             "%s 状態遷移" % f["name"])
        ex_callers = [(c, "indirect") for c, _ in extra_callers.get(f["id"], [])]
        write_drawio_svg(layout_call(f, ex_callers, e.get("indirect", []), e.get("entry_note")),
                         os.path.join(IMG, "call_%s.drawio.svg" % sl), "%s 関係" % f["name"])
    for name, (lay, title) in figs.items():
        write_drawio_svg(lay, os.path.join(IMG, "hw_%s.drawio.svg" % name), title)
    pd = perf_load()
    nperf = perf_charts(pd) if pd else 0
    if nperf:
        print("OK: 性能の章のグラフ %d 枚" % nperf)
    write_adoc(allf, descs)
    print("OK: %d 関数、図 %d 枚(状態遷移図 %d 枚、ConnectX の章 %d 枚)" % (
        len(allf), 2 * len(allf) + nstate + len(figs), nstate, len(figs)))
    write_html()


def write_html():
    """asciidoctor があれば docs/spec.html も作る(:data-uri: で図を埋め込むので 1 ファイルで見られる)。
    docs/ は GitHub Pages で公開している(master の /docs)。
    警告が 1 つでも出たら失敗にする(表の崩れなどを見逃さないため)。"""
    exe = shutil.which("asciidoctor")
    if exe is None:
        print("注意: asciidoctor が無いので HTML は作らない(sudo apt install asciidoctor)")
        return
    src = os.path.join(SPEC, "bfmem_spec.adoc")
    dst = os.path.join(ROOT, "docs", "spec.html")
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    r = subprocess.run([exe, "--failure-level=WARN", "-o", dst, src], cwd=SPEC)
    if r.returncode != 0:
        print("NG: asciidoctor が失敗した(上の警告を見ること)")
        sys.exit(1)
    print("OK: %s(%d KiB)" % (os.path.relpath(dst, ROOT), os.path.getsize(dst) // 1024))


if __name__ == "__main__":
    main()
