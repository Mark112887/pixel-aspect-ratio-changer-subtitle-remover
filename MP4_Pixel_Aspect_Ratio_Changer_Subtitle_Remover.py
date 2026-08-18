# Pixel Aspect Ratio Changer + Subtitle Remover

import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from fractions import Fraction
import subprocess
import sys
import os
import re
import math
import json
import threading
import time

# ─── Windows DND support (pywin32 + ctypes for DragQueryFile) ──────────────
import ctypes
from ctypes import wintypes

WM_DROPFILES = 0x0233

_CallWindowProcW = ctypes.WINFUNCTYPE(
    ctypes.c_long,
    ctypes.c_void_p, wintypes.HWND, wintypes.UINT,
    wintypes.WPARAM, wintypes.LPARAM
)(ctypes.windll.user32.CallWindowProcW)

# Correct ctypes signatures so large handle values don't overflow as int
_shell32 = ctypes.windll.shell32
_DragQueryFileW = _shell32.DragQueryFileW
_DragQueryFileW.argtypes = [ctypes.c_void_p, wintypes.UINT, ctypes.POINTER(wintypes.WCHAR), wintypes.UINT]
_DragQueryFileW.restype = wintypes.UINT
_DragFinish = _shell32.DragFinish
_DragFinish.argtypes = [ctypes.c_void_p]
_DragFinish.restype = ctypes.c_int


# ─── MP4Box helpers ──────────────────────────────────────────────────────

def get_mp4box_path():
    """Find mp4box.exe — bundled with PyInstaller or alongside the script."""
    candidates = []
    if hasattr(sys, '_MEIPASS'):
        candidates.append(os.path.join(sys._MEIPASS, 'mp4box.exe'))
    base_dir = os.path.dirname(os.path.abspath(
        sys.executable if getattr(sys, 'frozen', False) else __file__
    ))
    candidates.append(os.path.join(base_dir, 'mp4box.exe'))
    for c in candidates:
        if os.path.exists(c):
            return c
    return None


def run_mp4box(args, timeout=60):
    """Run mp4box; returns (returncode, combined_text).

    mp4box writes info to stderr on Windows — merge stdout+stderr.
    """
    mp4box = get_mp4box_path()
    if mp4box is None:
        raise RuntimeError("mp4box.exe not found.")
    r = subprocess.run(
        [mp4box] + args,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        timeout=timeout,
        encoding='utf-8', errors='replace',  # Never crash on undecodable bytes
        creationflags=subprocess.CREATE_NO_WINDOW,  # suppress child console window
    )
    return r.returncode, r.stdout


def run_mp4box_streamed(args, timeout=300, progress_callback=None):
    """Run mp4box with streaming stdout. Returns (returncode, full_text).

    Progress is detected by reading mp4Box's plain ASCII stdout, accumulating
    partial chunks across os.read() boundaries, and parsing "ISO File Writing:"
    counters once muxing starts.

    Calls progress_callback(pct) for each detected progress update.
    The callback is invoked from the caller's thread (same as this function).
    It must be responsible for thread safety if updating GUI (use root.after).
    """
    mp4box = get_mp4box_path()
    if mp4box is None:
        raise RuntimeError("mp4box.exe not found.")

    proc = subprocess.Popen(
        [mp4box] + args,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=0,
        creationflags=subprocess.CREATE_NO_WINDOW,  # suppress child console window
    )

    # Close stdin immediately — any mp4box process that tries to read stdin
    # will get EOF and either error out or continue without user input.
    # This prevents a silent hang when mp4box prompts for confirmation.
    proc.stdin.close()

    prev_stdout_pct  = -1         # track highest stdout-detected pct (ISO File Writing only)
    start_time       = time.time() # enforce timeout
    muxing_started   = False       # True once all imports complete, muxing begins
    _save_buf        = ''          # accumulate partial "Saving..." message across chunk boundaries
    _fw_buf          = ''          # accumulate partial "ISO File Writing:" text across chunks
    _output_chunks:  list[bytes] = []   # accumulate raw bytes for error reporting on failure

    while True:
        proc.poll()
        alive = proc.returncode is None
        elapsed = time.time() - start_time

        # ── Timeout guard ────────────────────────────────────────────────
        if elapsed >= timeout:
            if proc.poll() is None:  # still running — kill it
                proc.kill()
                proc.wait()
            return -1, f"Timeout after {timeout}s"

        # Progress is driven solely by ISO File Writing (N/M) counters.
        # No file-size polling during imports — it pollutes the progress signal.

        # Raw byte reads from stdout (unbuffered)
        try:
            data = os.read(proc.stdout.fileno(), 8192)
        except OSError as e:
            if alive:
                time.sleep(0.01)
                continue
            break

        if not data:
            if not alive:
                break
            time.sleep(0.02)
            continue

        _output_chunks.append(data)

        # Echo to the real console so mp4box's progress bar renders live
        try:
            sys.__stdout__.buffer.write(data)
            sys.__stdout__.buffer.flush()
        except Exception:
            pass

        # Decode and parse for progress text patterns (mp4Box writes plain ASCII)
        try:
            text = data.decode('latin-1')
        except Exception:
            text = ''

        if text.strip():
            # Detect muxing phase start — "Saving..." message can span chunk boundaries.
            if not muxing_started:
                _save_buf += text
                if 'Saving' in _save_buf and ('secs' in _save_buf or 'Interleaving' in _save_buf):
                    muxing_started = True
                    prev_stdout_pct = -1     # reset — new progress signal now active
                elif 'Saving' in _save_buf:
                    # Have "Saving" but not full message yet — keep accumulating
                    pass
                else:
                    _save_buf = ''  # discard non-saving text to prevent unbounded growth

            if progress_callback is not None and muxing_started:
                # mp4Box writes all 100 steps on ONE line separated by \r.
                # Chunk boundaries can split "ISO File Writing:" mid-string, so accumulate.
                _fw_buf += text

                # Only process if we have a complete "ISO File Writing" marker
                fw_lines = []
                if 'ISO File Writing' in _fw_buf:
                    fw_lines = [p for p in _fw_buf.split('\r') if 'ISO File Writing:' in p and p.strip()]
                if not fw_lines:
                    continue

                pct = None
                for part in fw_lines:
                    matches = list(re.finditer(r'\((\d+)/(\d+)\)', part))
                    for m in matches:
                        n, M = int(m.group(1)), int(m.group(2))
                        if M > 0:
                            candidate = min(100, int(n * 100 // M))
                            if pct is None or candidate > pct:
                                pct = candidate
                if pct is not None and (prev_stdout_pct < 0 or pct > prev_stdout_pct):
                    prev_stdout_pct = pct
                    progress_callback(prev_stdout_pct)


    rc = proc.wait()

    # Handle timeout manually (Popen without explicit wait(1))
    if rc == -1 and proc.poll() is None:
        proc.kill()
        proc.wait()
        return -1, "Timeout"

    # Decode full output for error reporting
    full_text = ''.join(p.decode('latin-1', errors='replace') for p in _output_chunks) if _output_chunks else ''
    return rc, full_text or (None if rc == 0 else "")


def extract_video_info(mp4_path):
    """Return (info_dict | None, error_msg | None)."""
    rc, text = run_mp4box(['-info', mp4_path], timeout=30)
    if rc != 0:
        return None, f"mp4box -info failed: {text}"

    # Safety: ensure text is a string (could be empty/missing on edge cases)
    if text is None:
        return None, "mp4box -info returned no output"

    # Echo probe output to console for visibility
    try:
        sys.__stdout__.write(text)
        sys.__stdout__.flush()
    except Exception:
        pass

    # Dimensions
    m = re.search(r'Visual Size\s+(\d+)\s+x\s+(\d+)', text)
    if not m:
        m = re.search(r'width=(\d+)\s+height=(\d+)', text)
    if not m:
        return None, "Could not parse video dimensions"
    width, height = int(m.group(1)), int(m.group(2))

    # Track IDs
    video_track_id = None
    subtitle_track_ids = []
    lines = text.splitlines()
    cur_id = None
    for line in lines:
        tm = re.search(r'TrackID\s+(\d+)', line)
        if tm:
            cur_id = int(tm.group(1))
        if cur_id is not None:
            typ = re.search(r'Type\s+"(\w+):', line)
            if typ:
                pfx = typ.group(1)
                if pfx == 'vide' and video_track_id is None:
                    video_track_id = cur_id
                elif pfx in ('subt', 'text'):
                    subtitle_track_ids.append(cur_id)

    if video_track_id is None:
        return None, "Could not find video track ID"

    return {
        'width': width,
        'height': height,
        'video_track_id': video_track_id,
        'subtitle_track_ids': subtitle_track_ids,
    }, None



# ─── Settings persistence ──────────────────────────────────────────────

def _settings_path():
    """Return a path for a JSON settings file next to the script/executable."""
    base = os.path.dirname(os.path.abspath(
        sys.executable if getattr(sys, 'frozen', False) else __file__
    ))
    return os.path.join(base, 'settings.json')


def _load_output_dir():
    """Load the previously saved output directory, or None."""
    try:
        with open(_settings_path(), 'r') as f:
            data = json.load(f)
        return data.get('output_dir')
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def _save_output_dir(path):
    """Save the output directory to the settings file."""
    try:
        with open(_settings_path(), 'r') as f:
            data = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        data = {}
    data['output_dir'] = path
    with open(_settings_path(), 'w') as f:
        json.dump(data, f, indent=2)


def _ensure_default_output_dir():
    """Ensure a default output directory exists.

    Returns the output directory path:
    - previously saved one if available;
    - otherwise creates (if missing) and returns a 'Processed Files' folder
      next to the script/executable.
    """
    saved = _load_output_dir()
    if saved and os.path.isdir(saved):
        return saved

    base = os.path.dirname(os.path.abspath(
        sys.executable if getattr(sys, 'frozen', False) else __file__
    ))
    default = os.path.join(base, 'Processed Files')
    os.makedirs(default, exist_ok=True)
    return default


# ─── PAR calculation ─────────────────────────────────────────────────────

def calculate_par(width, height, dar_w=16, dar_h=9):
    """Return (fraction_str like "256:81", float_value)."""
    dar = dar_w / dar_h
    calculated_dar = width / height
    par = dar / calculated_dar
    frac = Fraction(par).limit_denominator(1000)
    return f"{frac.numerator}:{frac.denominator}", float(frac)


def parse_dar(dar_str):
    """Parse a DAR string like '16:9', '4/3', '2.35:1' → (dar_w, dar_h) ints.

    Raises ValueError on bad input.
    """
    dar_str = dar_str.strip()
    sep = re.search(r'[/:]', dar_str)
    if not sep:
        raise ValueError(f"Invalid DAR format: {dar_str!r}. Use 'W:H' or 'W/H'.")
    left, right = dar_str[:sep.start()], dar_str[sep.end():]
    left_f, right_f = float(left), float(right)
    if right_f == 0:
        raise ValueError("DAR denominator cannot be zero.")

    # Determine scale needed to convert both sides to integers.
    # We look at the raw text — each decimal digit means *10.
    scale = 1
    for token in (left, right):
        token = token.strip()
        dot = token.find('.')
        if dot != -1:
            digits = len(token[dot + 1:])
            scale *= (10 ** digits)

    left_i = int(round(left_f * scale))
    right_i = int(round(right_f * scale))
    g = math.gcd(left_i, right_i)
    return left_i // g, right_i // g


# ─── File processing ─────────────────────────────────────────────────────

def process_file(mp4_path, output_dir, dar_str="16:9", remove_subs=True, delete_orig=False, progress_callback=None):
    """Process one MP4 — set PAR + optionally remove subtitles.  Returns (ok, msg)."""
    info, err = extract_video_info(mp4_path)
    if info is None:
        return False, f"Extract info failed: {err}"

    try:
        dar_w, dar_h = parse_dar(dar_str)
    except ValueError as e:
        return False, f"Invalid DAR: {e}"

    par_str, _ = calculate_par(info['width'], info['height'], dar_w, dar_h)
    basename = os.path.splitext(os.path.basename(mp4_path))[0]
    output_path = os.path.join(output_dir, f"{basename}.mp4")

    cmd = ['-add', mp4_path]
    cmd.extend(['-par', f"{info['video_track_id']}={par_str}"])
    if remove_subs:
        for sid in info['subtitle_track_ids']:
            cmd.extend(['-rem', str(sid)])
    cmd.extend(['-new', output_path])

    rc, out_text = run_mp4box_streamed(
        cmd, timeout=300, progress_callback=progress_callback
    )
    if rc != 0:
        return False, f"mp4box failed (rc={rc}):\n{out_text}"

    success_msg = ""
    if os.path.exists(output_path):
        msg = f"{info['width']}x{info['height']}  →  PAR {par_str}"
        if remove_subs:
            subs = info['subtitle_track_ids'] if info['subtitle_track_ids'] else "none"
            msg += f"  subs removed: {subs}"
        else:
            msg += "  subs kept"
        success_msg = msg

        # Optionally delete the original file after successful processing
        if delete_orig:
            try:
                os.remove(mp4_path)
                success_msg += f"  deleted original"
            except OSError as e:
                success_msg += f"  (could not delete original: {e})"

        return True, msg
    return False, "mp4box ran but output file was not created"


# ─── GUI ─────────────────────────────────────────────────────────────────

class App:
    def __init__(self, root):
        self.root = root
        self.root.title("MP4 Pixel Aspect Ratio Changer + Subtitle Remover")
        self.root.minsize(660, 560)
        self.root.update_idletasks()
        self.root.resizable(False, False)
        self.root.configure(bg="#1a1b26")

        self.file_list = []
        self.processing = False
        # Auto-determine output directory: saved choice or default 'Processed Files'
        self.output_dir = _ensure_default_output_dir()

        # Per-file DAR storage (individual mode) — keyed by absolute path.
        # Values are saved via trace callback on indiv_dar_str, not KeyRelease events.
        self.file_dar = {}
        self.selected_file_idx = -1  # index into file_list of currently selected file
        self.batch_mode_var = tk.BooleanVar(value=True)  # True = batch, False = individual

        # Single StringVar for ALL DAR display/editing — works in both batch and individual mode.
        # trace_add fires on EVERY write (typing + programmatic .set()), mirroring the working MKV tool.
        self.dar_str = tk.StringVar(value="16:9")
        self._dar_last_valid = "16:9"  # track last valid DAR for invalid-input revert
        self._restoring_file = False   # guard: skip per-file save during programmatic restore

        # Trace callback — validates input and saves per-file settings in one shot.
        def _dar_trace(*_args):
            """Trace on dar_str — validates, reverts invalid input, and saves per-file overrides."""
            val = self.dar_str.get()

            # Validate: digits, colons, slashes only; must contain a separator
            sep = re.search(r'[:/]', val)
            if sep:
                left, right = val[:sep.start()], val[sep.end():]
                if not left or not right:
                    return  # partial (e.g. "16:" or ":9") — valid for typing
                if all(c.isdigit() for c in left) and all(c.isdigit() for c in right):
                    self._dar_last_valid = val
                    self._save_indiv_dar()  # saves per-file override for selected file
                    return
            else:
                if val and all(c.isdigit() for c in val):
                    self._dar_last_valid = val
                    self._save_indiv_dar()
                    return

            # Invalid input — revert to last valid value, unless empty (user cleared)
            if not val:
                return  # allow clearing the field entirely without saving or reverting
            try:
                self.dar_str.set(self._dar_last_valid)
            except tk.TclError:
                pass

        self.dar_str.trace_add('write', _dar_trace)

        # Colours (stored as instance attrs so helper methods can reference them)
        self._BG      = "#1a1b26"
        self._CARD    = "#24283b"
        self._FG      = "#c0caf5"
        self._ACCENT  = "#7aa2f7"
        self._GREEN   = "#9ece6a"
        self._RED     = "#f7768e"
        self._MUTED   = "#565f89"

        # Local aliases used in __init__ body
        BG      = self._BG
        CARD    = self._CARD
        FG      = self._FG
        ACCENT  = self._ACCENT
        GREEN   = self._GREEN
        RED     = self._RED
        MUTED   = self._MUTED

        # ── Drop zone ────────────────────────────────────────────────
        self.drop_frame = tk.Frame(root, bg=CARD, height=100,
                                   highlightbackground="#414868", highlightthickness=2)
        self.drop_frame.pack(fill="x", padx=14, pady=10)
        self.drop_frame.pack_propagate(False)

        self.drop_icon = tk.Label(self.drop_frame, text="📂", font=("Segoe UI Emoji", 28),
                                  bg=CARD, fg=FG)
        self.drop_icon.place(relx=0.15, rely=0.4, anchor="center")

        self.drop_label = tk.Label(self.drop_frame,
                                   text="Drag & Drop MP4 Files or Folders here\nor click Browse",
                                   font=("Segoe UI", 10), bg=CARD, fg=MUTED, justify="center")
        self.drop_label.place(relx=0.55, rely=0.4, anchor="center")

        self.drop_frame.bind("<Button-1>", self._browse)
        self.drop_frame.configure(cursor="hand2")

        # Hover effect
        def on_enter(_e):
            self.drop_frame.configure(highlightbackground=ACCENT)
        def on_leave(_e):
            self.drop_frame.configure(highlightbackground="#414868")
        self.drop_frame.bind("<Enter>", on_enter)
        self.drop_frame.bind("<Leave>", on_leave)

        # ── File list ────────────────────────────────────────────────
        list_frame = tk.Frame(root, bg=BG)
        list_frame.pack(fill="both", expand=True, padx=14, pady=(0, 8))

        hdr = tk.Label(list_frame, text="Files & Status", font=("Segoe UI", 9, "bold"),
                       bg=BG, fg=MUTED)
        hdr.pack(anchor="nw")

        self.txt = tk.Text(list_frame, height=14,
                           font=("Consolas", 9), bg="#16171a", fg=FG,
                           insertbackground=ACCENT, state="disabled",
                           highlightthickness=0, wrap="word")
        # Configure selection and hover highlight tags for individual mode file selection
        self.txt.tag_configure("sel_highlight", background="#2d345c", foreground=FG)
        self.txt.tag_configure("hover_highlight", background="#1e2340")
        # Click handler for individual mode file selection (double-click on a filename line)
        self.txt.bind("<Double-Button-1>", self._on_file_click)
        self.txt.bind("<Button-1>", self._on_file_click)  # single-click also works in individual mode
        # Track selected file text range for highlighting
        self._sel_tag_start = None
        self._sel_tag_end = None
        # Hover tracking for individual mode
        self._hover_line_idx = None
        vsb = ttk.Scrollbar(list_frame, command=self.txt.yview)
        self.txt.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        self.txt.pack(fill="both", expand=True)

        # ── Info bar ─────────────────────────────────────────────────
        self.info_var = tk.StringVar(value=None)
        self.info_lbl = tk.Label(root, textvariable=self.info_var,
                                 font=("Segoe UI", 9), bg=BG, fg=MUTED, anchor="w")
        self.info_lbl.pack(fill="x", padx=16, pady=(0, 4))

        # ── DAR input row with mode toggle ────────────────────────────
        dar_row = tk.Frame(root, bg=BG)
        dar_row.pack(fill="x", padx=16, pady=(0, 2))

        # DAR input row — label + toggle on left, entry on right
        dar_frame_inner = tk.Frame(dar_row, bg=BG)
        dar_frame_inner.pack(fill="x", expand=True)

        # Mode toggle — compact inline control
        mode_grp = tk.Frame(dar_frame_inner, bg=BG)
        mode_grp.pack(side="left")
        self.mode_toggle_label = tk.Label(mode_grp, text="Mode:", font=("Segoe UI", 9),
                                          bg=BG, fg=MUTED).pack(side="left", padx=(0, 4))

        toggle_inner = tk.Frame(mode_grp, bg="#3b4261")
        toggle_inner.pack(side="left")

        self.mode_btn_batch = tk.Button(
            toggle_inner, text="Batch", font=("Segoe UI", 9),
            width=10, cursor="hand2", relief="flat", bd=0,
            bg=self._ACCENT, fg="#1a1b26"
        )
        self.mode_btn_batch.bind("<Button-1>", lambda e: self._set_mode(True))
        self.mode_btn_batch.pack(side="left")

        self.mode_btn_indiv = tk.Button(
            toggle_inner, text="Individual", font=("Segoe UI", 9),
            width=10, cursor="hand2", relief="flat", bd=0,
            bg="#3b4261", fg=self._MUTED
        )
        self.mode_btn_indiv.bind("<Button-1>", lambda e: self._set_mode(False))
        self.mode_btn_indiv.pack(side="left", padx=(2, 0))

        # Update visibility when toggle changes (use old-style .trace() for compat)
        self.batch_mode_var.trace_add('write', lambda *_: self._update_mode_visibility())

        # Initialize visual state
        self._update_mode_toggle_visual()

        # DAR entry — aligned on the same row
        tk.Label(dar_frame_inner, text="Desired Aspect Ratio:", font=("Segoe UI", 9),
                 bg=BG, fg=MUTED).pack(side="left", padx=(18, 6))

        # Use ttk.Entry with themed styling — avoids the Windows Tk bug where
        # custom bg on tk.Entry blocks keyboard events (select_range in <FocusIn>).
        self.style = ttk.Style()
        self.style.theme_use('clam')  # 'clam' theme respects fieldbackground on Windows
        self.style.configure(
            "DAR.TEntry",
            fieldbackground="#16171a",
            foreground=FG,
            font=("Consolas", 9),
            padding=3
        )
        self.dar_entry = ttk.Entry(dar_frame_inner, style="DAR.TEntry", textvariable=self.dar_str, width=8)
        self.dar_entry.insert(0, "16:9")
        self.dar_entry.pack(side="left", padx=(6, 0))

        # Input validation — only digits and ':' allowed; editing keys pass through
        _dar_edit_keys = frozenset(
            ('BackSpace', 'Delete', 'Home', 'End', 'Left', 'Right',
             'SelectAll', 'Key_A', 'Key_C', 'Key_V', 'Key_X')
        )
        def _dar_valid(_event):
            if _event.keysym in _dar_edit_keys:
                return  # editing / navigation keys always allowed
            ch = _event.char
            if ch and not (ch.isdigit() or ch == ":"):
                return "break"
        self.dar_entry.bind("<KeyPress>", _dar_valid)

        # Select all text on focus so user can type immediately to replace it.
        def _select_dar(_event=None):
            self.dar_entry.selection_range(0, "end")
        self.dar_entry.bind("<FocusIn>", _select_dar)

        # Update visibility based on current mode
        self._update_mode_visibility()

        # ── Remove Subtitles checkbox ────────────────────────────────
        tk.Label(dar_row, text="", bg=BG, width=2).pack(side="left")
        self.remove_subs_var = tk.BooleanVar(value=False)
        subs_cb = tk.Checkbutton(
            dar_row, text="Remove Subtitles", variable=self.remove_subs_var,
            font=("Segoe UI", 9), bg=BG, fg=FG,
            activebackground=BG, selectcolor=CARD, anchor="w", cursor="hand2"
        )
        subs_cb.pack(side="left")

        # ── Delete Original file checkbox ────────────────────────────
        self.delete_orig_var = tk.BooleanVar(value=False)
        del_cb = tk.Checkbutton(
            dar_row, text="Delete Original", variable=self.delete_orig_var,
            font=("Segoe UI", 9), bg=BG, fg=FG,
            activebackground=BG, selectcolor=CARD, anchor="w", cursor="hand2"
        )
        del_cb.pack(side="left", padx=(18, 0))

        # ── Progress bars ────────────────────────────────────────────
        self.style = ttk.Style()
        self.style.configure("custom.Horizontal.TProgressbar",
                             background=ACCENT, troughcolor="#16171a", thickness=8)

        progress_frame = tk.Frame(root, bg=BG)
        progress_frame.pack(fill="x", padx=14, pady=(0, 6))

        # Current file progress (top) — percentage label above bar
        self.lbl_file = tk.Label(progress_frame, text="Current File: 0%", font=("Segoe UI", 11, "bold"),
                                 bg=BG, fg=ACCENT, anchor="w")
        self.lbl_file.pack(fill="x")
        self.pbar_file_frame = tk.Frame(progress_frame, bg=BG)
        self.pbar_file_frame.pack(fill="x", pady=(0, 6))
        self.pbar_file = ttk.Progressbar(self.pbar_file_frame, style="custom.Horizontal.TProgressbar",
                                         mode="determinate", length=600)
        self.pbar_file.pack(padx=(8, 0), fill="x", expand=True)

        # Overall progress (bottom) — label + percentage above bar
        self.lbl_overall = tk.Label(progress_frame, text="Overall: 0%", font=("Segoe UI", 11, "bold"),
                                    bg=BG, fg=ACCENT, anchor="w")
        self.lbl_overall.pack(fill="x")
        self.pbar_overall_frame = tk.Frame(progress_frame, bg=BG)
        self.pbar_overall_frame.pack(fill="x")
        self.pbar = ttk.Progressbar(self.pbar_overall_frame, style="custom.Horizontal.TProgressbar",
                                    mode="determinate", length=600)
        self.pbar.pack(padx=(8, 0), fill="x", expand=True)

        # ── Buttons ──────────────────────────────────────────────────
        btn_row = tk.Frame(root, bg=BG)
        btn_row.pack(fill="x", padx=14, pady=6)

        self._btn("📁 Browse", self._browse, btn_row, side="left")
        self._btn("🗑 Clear",  self._clear,  btn_row, side="left")
        tk.Label(btn_row, text="", bg=BG, width=2).pack(side="left")
        self._btn("📂 Output Dir",  self._pick_output, btn_row, side="right")
        self.proc_btn = self._btn("▶  Process", self._start_process, btn_row,
                                  side="right", bg=GREEN, state="disabled")

        # ── CLI args ─────────────────────────────────────────────────
        for arg in sys.argv[1:]:
            for mp4 in self._collect_mp4s(arg):
                self.add_file(mp4)

        # ── Windows drag-and-drop hook ───────────────────────────────
        self._setup_win_dnd()

    def _btn(self, text, cmd, master, side="left", bg="#3b4261", **kw):
        b = tk.Button(master, text=text, command=cmd, font=("Segoe UI", 9),
                      width=10, bg=bg, fg="#e1e5ee", padx=6, pady=3,
                      activebackground="#474c68", activeforeground="white",
                      relief="flat", cursor="hand2")
        b.config(**kw)
        b.pack(side=side, padx=3)
        return b

    def _dnd_log(self, msg):
        """Append a DND diagnostic message to the app text area."""
        self._append_text(msg + "\n", color="#7aa2f7")

    # -- Windows DND via pywin32 --
    def _setup_win_dnd(self):
        try:
            import win32gui  # ensures pywin32 is available
            self.root.after(200, self._enable_dnd_delayed)
        except ImportError as e:
            self._dnd_log(f"pywin32 not available ({e}), DND disabled")
        except Exception as e:
            self._dnd_log(f"Setup failed: {e}")

    def _enable_dnd_delayed(self):
        import win32gui

        try:
            # Apply DND to the drop frame window, NOT the root Tk window.
            # Subclassing the root's WNDPROC breaks Tk's message pump for
            # keyboard input on child widgets (see: DAR entry box issue).
            target = self.drop_frame
            hwnd = int(target.winfo_id())

            # --- DragAcceptFiles (shell32) ---
            result = ctypes.windll.shell32.DragAcceptFiles(hwnd, True)
            if not result:
                self._dnd_log(f"DragAcceptFiles returned FALSE (hwnd=0x{hwnd:x})")
                return

            # --- Subclass WNDPROC on drop frame only ---
            GWLP_WNDPROC = -4
            original_proc = win32gui.GetWindowLong(hwnd, GWLP_WNDPROC)
            self._dnd_original_proc = original_proc  # keep alive (no GC)

            def wnd_callback(h, msg, wp, lp):
                if msg == WM_DROPFILES:
                    try:
                        count = _DragQueryFileW(wp, -1, None, 0)
                        dropped_paths = []
                        for i in range(count):
                            buf = ctypes.create_unicode_buffer(260)
                            _DragQueryFileW(wp, i, buf, 260)
                            dropped_paths.append(buf.value)
                        _DragFinish(wp)
                        mp4s = []
                        for dp in dropped_paths:
                            mp4s.extend(self._collect_mp4s(dp))
                        added = sum(1 for f in mp4s if self.add_file(f))
                        self._dnd_log(f"Added {added} mp4(s).")
                    except Exception as e:
                        self._dnd_log(f"error querying drop: {e}")
                    return 0
                # Forward to original proc
                return _CallWindowProcW(self._dnd_original_proc, h, msg, wp, lp)

            win32gui.SetWindowLong(hwnd, GWLP_WNDPROC, wnd_callback)



        except Exception as e:
            self._dnd_log(f"enable failed: {type(e).__name__}: {e}")

    @staticmethod
    def _collect_mp4s(path):
        """Return a list of .mp4 paths from *path*.

        If *path* is a file → return it (if .mp4).
        If *path* is a directory  → walk the tree and return all .mp4 files.
        """
        if os.path.isfile(path) and path.lower().endswith(".mp4"):
            return [path]
        if os.path.isdir(path):
            mp4s = []
            for root, _dirs, files in os.walk(path):
                for fname in files:
                    if fname.lower().endswith(".mp4"):
                        mp4s.append(os.path.join(root, fname))
            return mp4s
        return []

    # -- file management --
    def _browse(self, event=None):
        files = filedialog.askopenfilenames(
            title="Select MP4 Files", filetypes=[("MP4 Files", "*.mp4")]
        )
        for f in files:
            self.add_file(f)

    def add_file(self, path):
        if path not in self.file_list and os.path.isfile(path):
            self.file_list.append(path)
            self._append_text(os.path.basename(path) + "\n", color="#c0caf5")
            # Clear file selection highlight when files change
            try:
                self.txt.tag_remove("sel_highlight", "1.0", "end")
            except tk.TclError:
                pass
            self._sel_tag_start = None
            self._sel_tag_end = None
            self.selected_file_idx = -1
            self._update_info()
            if not self.processing and self.output_dir:
                self.proc_btn.config(state="normal")
            return True
        return False

    def _clear(self):
        self.file_list.clear()
        self.selected_file_idx = -1
        # Remove file selection highlights
        try:
            self.txt.tag_remove("sel_highlight", "1.0", "end")
        except tk.TclError:
            pass  # tag not present yet
        self._sel_tag_start = None
        self._sel_tag_end = None
        self.txt.config(state="normal")
        self.txt.delete("1.0", "end")
        self.txt.config(state="disabled")
        self.pbar['value'] = 0
        self._update_info()
        if not self.processing:
            self.proc_btn.config(state="disabled")

    def _update_info(self):
        """Update the info bar — shows file count only."""
        self.info_var.set(f"Files: {len(self.file_list)}")

    def _pick_output(self):
        d = filedialog.askdirectory(title="Choose Output Directory")
        if d:
            self.output_dir = d
            _save_output_dir(d)
            self._update_info()
            # Enable Process button now that we have a destination
            if not self.processing and self.file_list:
                self.proc_btn.config(state="normal", bg="#9ece6a")

    # -- processing --
    def _start_process(self):
        if not self.file_list or self.processing:
            return
        # Require output folder before processing
        if not self.output_dir:
            messagebox.showwarning("No Output Folder",
                                  "Please select an output folder first.\n\nClick 📂 Output Dir to choose a destination.")
            return
        # Validate DAR before starting
        try:
            parse_dar(self.dar_entry.get())
        except ValueError as e:
            messagebox.showerror("Invalid DAR", str(e))
            return
        threading.Thread(target=self._process, daemon=True).start()

    def _process(self):
        is_batch = self.batch_mode_var.get()

        # Flush any active edit to file_dar
        self._flush_current_edit()

        self.processing = True
        self._tk(lambda: self.proc_btn.config(state="disabled", bg="#3b4261"))
        mode_label = "Batch" if is_batch else "Individual"
        self._tk(lambda: self.info_var.set(f"Processing in {mode_label} mode…"))
        self._tk(lambda: self._append_text(f"\n── processing ({mode_label} mode) ──\n", color="#565f89"))

        total = len(self.file_list)
        ok = fail = 0

        # Track the highest percentage seen per file for monotonic bar fill
        _max_pct = [0]

        def _file_progress(pct):
            if not self.root.winfo_exists():
                return  # Window closed mid-process
            if pct > _max_pct[0]:
                _max_pct[0] = pct
            self._tk(lambda v=_max_pct[0]: self._set_prog_file(v))

        for i, fp in enumerate(self.file_list, 1):
            if not os.path.isfile(fp):
                self._tk(lambda fn=os.path.basename(fp):
                         self._append_text(f"⊘ SKIP {fn} (not found)\n", color="#f7768e"))
                fail += 1
                continue

            self._tk(lambda: self._set_prog_file(0))
            _max_pct[0] = 0

            # Determine the DAR to use for this file
            dar_str = self.dar_entry.get() if is_batch else self.file_dar.get(fp, self.dar_entry.get())
            fname = os.path.basename(fp)
            self._tk(lambda n=fname, ix=i, t=total:
                     self._append_text(f"[{ix}/{t}] {n} → DAR {dar_str}\n", color="#c0caf5"))
            self._tk(lambda prog=i * 100 // total: self._set_prog(prog))

            s, msg = process_file(fp, self.output_dir, dar_str,
                                  remove_subs=self.remove_subs_var.get(),
                                  delete_orig=self.delete_orig_var.get(),
                                  progress_callback=_file_progress)
            if s:
                ok += 1
                self._tk(lambda m=msg: self._append_text(f"  ✓ {m}\n", color="#9ece6a"))
            else:
                fail += 1
                self._tk(lambda m=msg: self._append_text(f"  ✗ {m}\n", color="#f7768e"))

        # Reset per-file bar when done
        self._tk(lambda: self._set_prog_file(0))

        self._tk(lambda: self._set_prog(100))
        self._tk(lambda: self.info_var.set(f"Done — ✓ {ok}   ✗ {fail}"))
        self._tk(lambda: self._append_text(
            f"\n═══ complete: {ok} ok, {fail} failed ═══\n", color="#7aa2f7"))

        self.processing = False
        self._tk(lambda: self.proc_btn.config(state="normal", bg="#9ece6a"))

    # -- Tk threading helpers --
    def _tk(self, fn):
        self.root.after(0, fn)

    def _set_prog(self, v):
        self.pbar['value'] = v
        if hasattr(self, 'lbl_overall'):
            self.lbl_overall.config(text=f"Overall: {v}%")

    def _set_prog_file(self, v):
        self.pbar_file['value'] = v
        self.lbl_file.config(text=f"Current File: {v}%")

    def _append_text(self, msg, color=None):
        self.txt.config(state="normal")
        if color:
            self.txt.tag_configure(color, foreground=color)
            self.txt.insert("end", msg, color)
        else:
            self.txt.insert("end", msg)
        self.txt.config(state="disabled")
        self.txt.see("end")

    # ── Mode toggle helpers ────────────────────────────────────────

    def _update_mode_visibility(self):
        """Update the mode toggle buttons and handle per-mode side effects."""
        if self.batch_mode_var.get():
            # Clear selection when leaving individual mode
            self.selected_file_idx = -1
            try:
                self.txt.tag_remove("sel_highlight", "1.0", "end")
            except tk.TclError:
                pass

    def _set_mode(self, batch):
        """Switch between batch (True) and individual (False) mode."""
        if self.batch_mode_var.get() == batch:
            return  # already in that mode

        # CRITICAL: Save any pending per-file edit BEFORE batch_mode_var changes.
        # Changing batch_mode_var triggers _update_mode_visibility synchronously,
        # which sets selected_file_idx = -1. If we don't save before that, the
        # current file's DAR is lost when switching away.
        self._save_indiv_dar()

        self.batch_mode_var.set(batch)

        # Sync indiv_dar_str with batch default when entering individual mode.
        # Guard prevents the trace callback from saving a "default" as a per-file override.
        self._restoring_file = True
        if not batch and self.file_list and self.selected_file_idx >= 0:
            fp = self.file_list[self.selected_file_idx]
            stored = self.file_dar.get(fp, "16:9")
            self.dar_str.set(stored)
        else:
            self.dar_str.set("16:9")
        self._restoring_file = False

        # Update selected_file_idx when entering individual mode (default to file 1).
        if not batch and self.file_list:
            if self.selected_file_idx < 0:
                self.selected_file_idx = 0

        self._update_mode_toggle_visual()

    def _update_mode_toggle_visual(self):
        """Swap highlight between the two toggle buttons."""
        is_batch = self.batch_mode_var.get()
        if is_batch:
            # Active = Batch (accent bg, dark text)
            self.mode_btn_batch.config(bg=self._ACCENT, fg="#1a1b26")
            # Inactive = Individual
            self.mode_btn_indiv.config(bg="#3b4261", fg=self._MUTED)
        else:
            # Active = Individual (accent bg, dark text)
            self.mode_btn_indiv.config(bg=self._ACCENT, fg="#1a1b26")
            # Inactive = Batch
            self.mode_btn_batch.config(bg="#3b4261", fg=self._MUTED)


    def _on_file_click(self, event):
        """Handle click on a file in the text widget (individual mode).

        Uses mouse coordinates (@x,y) to determine which line was clicked,
        since the text widget is disabled and has no visible cursor.

        Follows save-before-switch pattern from working MKV tool: saves current file's
        settings BEFORE loading the new one.
        """
        if self.batch_mode_var.get() or self.processing or not self.file_list:
            return

        # Save any pending per-file edit for the CURRENTLY selected file first
        # (mirrors working MKV tool's _save_current_file_settings call in _on_text_click)
        if 0 <= self.selected_file_idx < len(self.file_list):
            self._save_indiv_dar()

        try:
            # Convert mouse coords → text index → line number (1-based)
            idx = self.txt.index(f"@{event.x},{event.y}")
            line_num = int(idx.split('.')[0])

            if line_num < 1 or line_num > len(self.file_list):
                return
        except (ValueError, IndexError):
            return

        self.selected_file_idx = line_num - 1
        fp = self.file_list[self.selected_file_idx]

        # Remove old selection highlight and add new one to clicked line
        try:
            self.txt.tag_remove("sel_highlight", "1.0", "end")
        except tk.TclError:
            pass

        tag_start = f"{line_num}.0"
        tag_end = f"{line_num}.end"
        self.txt.tag_add("sel_highlight", tag_start, tag_end)
        self._sel_tag_start = tag_start
        self._sel_tag_end = tag_end

        # Get DAR to display: visited files' overrides → batch default.
        # Unvisited files show the batch default — nothing stored yet.
        # IMPORTANT: wrap in _restoring_file guard so the StringVar trace callback
        # doesn't try to save the restored value as a per-file override.
        stored_dar = self.file_dar.get(fp, "16:9")
        self._restoring_file = True
        self.dar_str.set(stored_dar)
        self._restoring_file = False

    def _on_file_hover(self, event):
        """Track mouse motion over file lines for hover highlighting in individual mode.

        Removes hover from previously-hovered line and adds it to the new one.
        Selected file keeps its sel_highlight (never overridden by hover).
        """
        if self.batch_mode_var.get() or self.processing:
            return
        try:
            idx = self.txt.index(f"@{event.x},{event.y}")
            line_num = int(idx.split('.')[0])

            # Remove old hover highlight
            if self._hover_line_idx is not None and 1 <= self._hover_line_idx <= len(self.file_list):
                try:
                    self.txt.tag_remove("hover_highlight",
                                        f"{self._hover_line_idx}.0", f"{self._hover_line_idx}.end")
                except tk.TclError:
                    pass

            # Check if this line is the selected file — don't hover-select it
            current_file_num = line_num  # 1-based
            if self.selected_file_idx >= 0:
                sel_file_num = self.selected_file_idx + 1  # convert to 1-based
                if current_file_num == sel_file_num:
                    self._hover_line_idx = None
                    return

            if 1 <= line_num <= len(self.file_list):
                tag_start = f"{line_num}.0"
                tag_end = f"{line_num}.end"
                # Don't highlight selected file with hover color
                try:
                    self.txt.tag_remove("hover_highlight", tag_start, tag_end)
                    self.txt.tag_add("hover_highlight", tag_start, tag_end)
                except tk.TclError:
                    pass
                self._hover_line_idx = line_num
            else:
                if self._hover_line_idx is not None:
                    try:
                        self.txt.tag_remove("hover_highlight",
                                            f"{self._hover_line_idx}.0", f"{self._hover_line_idx}.end")
                    except tk.TclError:
                        pass
                self._hover_line_idx = None
        except (ValueError, IndexError):
            pass

    def _get_current_dar(self, idx):
        """Return the DAR to use for file at *idx* based on current mode."""
        if self.batch_mode_var.get():
            return self.dar_entry.get()
        # Individual mode: use per-file DAR (falls back to batch default)
        fp = self.file_list[idx]
        return self.file_dar.get(fp, self.dar_entry.get())

    def _save_indiv_dar(self):
        """Save the current indiv_dar_str value to file_dar for the selected file.

        Called from the StringVar trace callback (fires on every write regardless of focus).
        Mirrors the working MKV tool's pattern: saves whenever indiv_dar_str changes,
        skipped when _restoring_file is True (programmatic restore of another file's settings).
        """
        # Save nothing in batch mode — no per-file overrides apply
        if self.batch_mode_var.get():
            return

        # Save only when a file is actually selected
        if not (0 <= self.selected_file_idx < len(self.file_list)):
            return

        dar = self.dar_str.get().strip()
        if not dar:
            return

        fp = self.file_list[self.selected_file_idx]

        # Validate DAR format before persisting — partial input like "3" (no separator)
        # will fail parse_dar and not be saved. Once a valid DAR is typed (e.g., '3:2'),
        # it persists to storage for the selected file.
        try:
            parse_dar(dar)
        except ValueError:
            return  # Invalid DAR — don't save yet

        self.file_dar[fp] = dar

    def _flush_current_edit(self):
        """Save any pending per-file edit then clear selection.

        Called before processing to ensure the current file's DAR is saved.
        """
        self._save_indiv_dar()
        self.selected_file_idx = -1



# ─── Entry point ─────────────────────────────────────────────────────────

if __name__ == "__main__":
    root = tk.Tk()
    try:
        app = App(root)
        root.mainloop()
    except Exception as e:
        # In case something crashes during startup, show the error before console closes
        messagebox.showerror("Startup Error", f"{type(e).__name__}: {e}\n\nCheck the console window for details.")
        print(f"\n[CRASH] {type(e).__name__}: {e}")
        import traceback
        traceback.print_exc()
