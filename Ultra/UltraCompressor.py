import os
import sys
import json
import threading
import tempfile
import subprocess
import shutil
import time
import queue
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from PIL import Image, ImageTk, ImageSequence

# -----------------------------
# Resource helpers
# -----------------------------

def resource_path(rel: str) -> str:
    """Return absolute path to a resource. Works when running normally and when bundled with PyInstaller onefile."""
    if getattr(sys, 'frozen', False):
        base = getattr(sys, '_MEIPASS', os.path.abspath('.'))
    else:
        base = os.path.abspath('.')
    return os.path.join(base, rel)

def _find_exe(name):
    """Use bundled exe if present, otherwise fall back to system PATH."""
    if sys.platform.startswith('win'):
        bundled = resource_path(f'{name}.exe')
        if os.path.exists(bundled):
            return bundled
    return shutil.which(name) or name

FFMPEG_EXE = _find_exe('ffmpeg')
FFPROBE_EXE = _find_exe('ffprobe')

# -----------------------------
# CUDA / NVENC detection
# -----------------------------

def ffmpeg_has_nvenc():
    """Check whether the bundled/system ffmpeg was built with NVENC support."""
    try:
        kwargs = {}
        if os.name == 'nt' and hasattr(subprocess, 'CREATE_NO_WINDOW'):
            kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
        res = subprocess.run([FFMPEG_EXE, '-hide_banner', '-encoders'],
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              text=True, check=False, **kwargs)
        return 'h264_nvenc' in (res.stdout or '')
    except Exception:
        return False


def list_cuda_devices():
    """Return [(index, name), ...] for available NVIDIA GPUs, or [] if none/nvidia-smi missing."""
    exe = shutil.which('nvidia-smi')
    if not exe:
        return []
    try:
        kwargs = {}
        if os.name == 'nt' and hasattr(subprocess, 'CREATE_NO_WINDOW'):
            kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
        res = subprocess.run([exe, '--query-gpu=index,name', '--format=csv,noheader'],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, check=False, **kwargs)
        if res.returncode != 0 or not res.stdout:
            return []
        devices = []
        for line in res.stdout.strip().splitlines():
            parts = [p.strip() for p in line.split(',', 1)]
            if len(parts) == 2 and parts[0].isdigit():
                devices.append((parts[0], parts[1]))
        return devices
    except Exception:
        return []

PREFS_FILE = resource_path('ultracomp.json')
DEFAULT_PREFS = {
    'keep_audio': True,
    'output_suffix': '_ultra',
    'show_anims': True,
    'debug_mode': False,
    'use_cuda': False,
    'cuda_device': '',
}

def load_prefs():
    try:
        with open(PREFS_FILE, 'r', encoding='utf-8') as f:
            data = json.load(f)
        return {**DEFAULT_PREFS, **data}
    except Exception:
        return dict(DEFAULT_PREFS)

def save_prefs(prefs: dict):
    try:
        with open(PREFS_FILE, 'w', encoding='utf-8') as f:
            json.dump(prefs, f, indent=2)
    except Exception:
        pass

# -----------------------------
# Colours
# -----------------------------
COLORS = {
    'bg_main': "#24223A",              # Main background of the window, outer frames, and labels.
    'bg_card': "#393951",              # Background of all "card" containers (LabelFrames for Source, Settings, Progress), animation box, and checkbuttons.
    'bg_card_alt': "#8F1E26",          # Background for unselected tabs, progress bar trough, text log box, scrollbars, and the secondary (Cancel) button.
    'bg_textbox': '#EAECF2',           # Background for the input text Entry fields.
    'text': "#D62331",                 # Primary foreground color for main text, headers, Entry inputs, and checkboxes.
    'text_muted': "#F2F2F2",           # Secondary text color for subheaders, footers, muted descriptions, and disabled button text.
    'accent': '#D11F2D',               # Main action "Compress" button, progress bar fill, top accent stripe, and input focus highlight ring.
    'accent_hover': '#B11B27',         # Hovered state for the "Compress" button.
    'accent_active': '#8A141E',        # Pressed/active state for the "Compress" button.
    'gold': "#C7C8DC",                 # "Browse..." and "Save as..." buttons, and bottom accent stripe.
    'gold_hover': '#B0B2C8',           # Hovered state for the gold buttons.
    'gold_active': "#9597AE",          # Pressed/active state for the gold buttons.
    'border': "#DFC6C9",               # Default outline for LabelFrames, text boxes, animation frame, and active state border for secondary buttons.
    'border_strong': "#5A5C77",        # Default border color for Entry fields before they gain focus.
}

APP_NAME = 'ultraCompressor'
APP_VERSION = 'v2.1'
APP_AUTHOR = 'Sul (TwinDrillz)'

VIDEO_EXTENSIONS = ('.mp4', '.mov', '.mkv', '.avi', '.webm', '.flv', '.wmv', '.m4v', '.mpg', '.mpeg')
VIDEO_FILETYPES = [("Video files", " ".join(f"*{ext}" for ext in VIDEO_EXTENSIONS))]

# -----------------------------
# Utilities
# -----------------------------

def bytes_from_mb(mb: float) -> int:
    return int(mb * 1024 * 1024)

def run_cmd(cmd, capture_output=False):
    try:
        cmd = list(cmd)
        kwargs = {}
        if os.name == 'nt' and hasattr(subprocess, 'CREATE_NO_WINDOW'):
            kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW

        if capture_output:
            res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False, text=True, **kwargs)
            return res.returncode, res.stdout, res.stderr
        else:
            res = subprocess.run(cmd, check=False, **kwargs)
            return res.returncode, None, None
    except Exception as e:
        return 1, '', str(e)


def ffprobe_duration(path):
    cmd = [FFPROBE_EXE, '-v', 'quiet', '-print_format', 'json',
           '-show_format', '-show_streams', path]
    rc, out, _ = run_cmd(cmd, capture_output=True)
    if rc == 0 and out:
        try:
            data = json.loads(out)
            d = data.get('format', {}).get('duration')
            if d and d != 'N/A':
                return float(d)
            best = None
            for s in data.get('streams', []):
                sd = s.get('duration')
                if sd and sd != 'N/A':
                    try:
                        v = float(sd)
                        if best is None or v > best:
                            best = v
                    except ValueError:
                        pass
            if best:
                return best
        except Exception:
            pass
    return None


def ffprobe_audio_bitrate(path):
    cmd = [FFPROBE_EXE, '-v', 'quiet', '-print_format', 'json',
           '-select_streams', 'a:0', '-show_streams', path]
    rc, out, _ = run_cmd(cmd, capture_output=True)
    if rc == 0 and out:
        try:
            streams = json.loads(out).get('streams', [])
            if not streams:
                return None
            s = streams[0]
            br = s.get('bit_rate')
            if br and str(br).isdigit() and int(br) > 0:
                return int(br)
            codec = s.get('codec_name', '')
            try:
                channels = int(s.get('channels', 2))
            except (ValueError, TypeError):
                channels = 2
            if codec in ('aac', 'mp3', 'opus', 'vorbis'):
                return channels * 64000
            if codec in ('ac3', 'eac3'):
                return channels * 48000
            if codec in ('pcm_s16le', 'pcm_s24le', 'flac', 'alac'):
                try:
                    sr = int(s.get('sample_rate', 44100))
                    bits = 24 if 's24' in codec else 16
                    return sr * channels * bits
                except (ValueError, TypeError):
                    pass
            if codec:
                return channels * 64000
        except Exception:
            pass
    return None

# ----------------------------------
# Compression logic
# ----------------------------------

def compute_bitrates(target_bytes, duration_s, audio_kbps=64):
    if not duration_s or duration_s <= 0:
        duration_s = 30.0
    total_bits = target_bytes * 8
    avg_kbps = total_bits / duration_s / 1000.0
    video_kbps = max(16, int(avg_kbps - audio_kbps))
    return video_kbps, int(audio_kbps)

def build_ffmpeg_cmd(input_path, output_path, video_kbps, audio_kbps,
                     scale=None, keep_audio=False, use_cuda=False, cuda_device=None):
    cmd = [FFMPEG_EXE, '-y', '-i', input_path]
    if scale:
        cmd += ['-vf', f"scale={scale}"]

    if use_cuda:
        cmd += ['-c:v', 'h264_nvenc', '-preset', 'medium', '-rc', 'vbr']
        if cuda_device not in (None, ''):
            cmd += ['-gpu', str(cuda_device)]
    else:
        cmd += ['-c:v', 'libx264', '-preset', 'slow']

    cmd += [
        '-b:v', f'{video_kbps}k',
        '-maxrate', f'{int(video_kbps * 1.2)}k',
        '-bufsize', f'{int(video_kbps * 2)}k'
    ]

    if keep_audio:
        cmd += ['-c:a', 'copy']
    else:
        cmd += ['-c:a', 'aac', '-b:a', f'{audio_kbps}k']

    cmd += ['-movflags', '+faststart', output_path]
    return cmd


def compress_to_target(input_path, output_path, target_bytes, progress_cb, log_cb,
                       stop_event=None, keep_audio=False, eta_cb=None, use_cuda=False, cuda_device=None):
    if not os.path.isfile(FFMPEG_EXE) or not os.path.isfile(FFPROBE_EXE):
        return False, "ffmpeg / ffprobe not found. Please bundle the executables with the app."

    if use_cuda:
        device_label = f"GPU {cuda_device}" if cuda_device not in (None, '') else "default GPU"
        log_cb(f"Encoding with NVIDIA NVENC ({device_label}).")

    start_time = time.time()
    duration = ffprobe_duration(input_path)
    
    log_cb(f"Source duration detected as {round(duration, 2) if duration else 'unknown'} seconds.")

    audio_bytes_est = 0
    default_audio_kbps = 64
    audio_kbps_for_calc = default_audio_kbps

    if keep_audio:
        audio_bps = ffprobe_audio_bitrate(input_path)
        if audio_bps and duration:
            audio_bytes_est = int(audio_bps * duration / 8)
            audio_kbps_for_calc = max(1, audio_bps // 1000)
            log_cb(f"Original audio requires roughly {audio_bytes_est/1024/1024:.2f} MB.")
        else:
            log_cb("No audio bitrate detected. Using standard estimate.")

    eff_duration = duration if duration and duration > 0 else 30.0
    effective_target = max(1, target_bytes - audio_bytes_est) if keep_audio else target_bytes
    
    if keep_audio:
        log_cb(f"Space remaining for video: {effective_target/1024/1024:.2f} MB.")

        min_video_bytes_est = int(16 * 1000 * eff_duration / 8)
        if audio_bytes_est + min_video_bytes_est >= target_bytes:
            return False, (
                f"Keeping the original audio would need about {audio_bytes_est/1024/1024:.2f} MiB on its own, "
                f"leaving no room for video within your {target_bytes/1024/1024:.2f} MiB target. "
                "Increase the target size or turn off 'Keep original audio (copy)' and try again."
            )

        video_kbps, _ = compute_bitrates(effective_target, duration, 0)
        a_kbps = audio_kbps_for_calc
    else:
        video_kbps, a_kbps = compute_bitrates(effective_target, duration, audio_kbps_for_calc)

    # --- Safety factor for NVENC to reduce first-pass overshoot ---
    if use_cuda:
        video_kbps = int(video_kbps * 0.95)
        log_cb(f"NVENC adjustment: video bitrate reduced to {video_kbps} kbps")

    log_cb(f"Calculated starting bitrates ‣ Video: {video_kbps} kbps | Audio: {a_kbps} kbps")

    scales = [None, '854:-2', '640:-2', '480:-2']
    attempt_counter = 0
    tmp_dir = tempfile.gettempdir()
    base = f"ultra_{int(time.time())}"

    local_v = video_kbps
    tolerance_bytes = 90 * 1024   # 90 KB tolerance (92160 bytes)

    for si, scale in enumerate(scales):
        for bi in range(3):
            attempt_counter += 1
            temp_out = os.path.join(tmp_dir, f"{base}_{si}_{bi}.mp4")
            cmd = build_ffmpeg_cmd(input_path, temp_out, local_v, a_kbps, scale=scale, keep_audio=keep_audio,
                                   use_cuda=use_cuda, cuda_device=cuda_device)
            
            res_str = scale or 'Original resolution'
            log_cb(f"Pass {attempt_counter}: {res_str} at {local_v} kbps...")

            try:
                popen_kwargs = {'stdout': subprocess.DEVNULL, 'stderr': subprocess.DEVNULL}
                if os.name == 'nt' and hasattr(subprocess, 'CREATE_NO_WINDOW'):
                    popen_kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
                proc = subprocess.Popen(cmd, **popen_kwargs)
            except Exception as e:
                return False, f"Failed to start ffmpeg: {e}"

            while proc.poll() is None:
                if stop_event and stop_event.is_set():
                    try:
                        proc.kill()
                    except:
                        pass
                    if os.path.exists(temp_out):
                        try:
                            os.remove(temp_out)
                        except:
                            pass
                    return False, "Cancelled by user."

                if os.path.exists(temp_out):
                    try:
                        size = os.path.getsize(temp_out)
                        pct = (size / target_bytes) * 100
                        progress_cb(min(pct, 99))
                        elapsed = max(1e-3, time.time() - start_time)
                        rate = size / elapsed if elapsed > 0 else 0
                        eta_secs = None
                        if rate > 0 and target_bytes > size:
                            eta_secs = int((target_bytes - size) / rate)
                        if eta_cb:
                            eta_cb(_format_eta(eta_secs) if eta_secs is not None else '')
                    except Exception:
                        pass
                time.sleep(0.3)

            if not os.path.exists(temp_out):
                log_cb("FFmpeg produced no output, trying again...")
                continue

            final_size = os.path.getsize(temp_out)
            log_cb(f"Finished Pass {attempt_counter}. Final size: {final_size/1024/1024:.2f} MB")

            # --- Success: accept if within target + tolerance ---
            if final_size <= target_bytes + tolerance_bytes:
                try:
                    shutil.move(temp_out, output_path)
                except Exception as e:
                    return False, f"Could not save file: {e}"
                progress_cb(100)
                if eta_cb:
                    eta_cb('')
                log_cb("Success! Target size achieved (within tolerance).")
                return True, output_path

            try:
                os.remove(temp_out)
            except:
                pass

            # --- Adaptive ratio-based correction (replaces fixed *0.8) ---
            ratio = target_bytes / final_size
            correction = ratio * 0.95          # bias toward undershoot for safety
            new_v = int(local_v * correction)
            local_v = max(16, new_v)
            log_cb(f"Adjusting video bitrate to {local_v} kbps (ratio: {ratio:.2f})")

    return False, (
        f"Couldn't reach {target_bytes/1024/1024:.2f} MiB after {attempt_counter} attempts "
        f"(down to {local_v}k video at 480p). Try a larger target size"
        + (", or turn off 'Keep original audio (copy)'." if keep_audio else ".")
    )

def _format_eta(seconds):
    try:
        if not seconds:
            return ''
        s = int(seconds)
        m, s = divmod(s, 60)
        h, m = divmod(m, 60)
        if h:
            return f'ETA: {h}h {m}m {s}s'
        if m:
            return f'ETA: {m}m {s}s'
        return f'ETA: {s}s'
    except Exception:
        return ''

# -----------------------------
# Animated GIF / still image widget
# -----------------------------
ANIM_BOX = (200, 120)

def _fit_image(img, box=ANIM_BOX):
    img.thumbnail(box, Image.LANCZOS)
    return img

class AnimPlayer(tk.Label):
    def __init__(self, master, **kwargs):
        super().__init__(master, **kwargs)
        self.config(width=ANIM_BOX[0], height=ANIM_BOX[1])
        self._frames = []
        self._delays = []
        self._idx = 0
        self._job = None
        self._running = False

    def load_gif(self, path):
        self.stop()
        self._frames = []
        self._delays = []
        try:
            img = Image.open(path)
            for frame in ImageSequence.Iterator(img):
                delay = frame.info.get('duration', 40)
                self._frames.append(ImageTk.PhotoImage(_fit_image(frame.copy().convert('RGBA'))))
                self._delays.append(max(20, delay))
        except Exception:
            return
        self._idx = 0
        self._running = True
        self._tick()

    def show_still(self, pil_image):
        self.stop()
        try:
            self._still = ImageTk.PhotoImage(_fit_image(pil_image.copy()))
            self.config(image=self._still)
        except Exception:
            pass

    def stop(self):
        self._running = False
        if self._job:
            try:
                self.after_cancel(self._job)
            except Exception:
                pass
            self._job = None

    def clear(self):
        self.stop()
        self.config(image='')
        self._frames = []

    def _tick(self):
        if not self._running or not self._frames:
            return
        self.config(image=self._frames[self._idx])
        delay = self._delays[self._idx]
        self._idx = (self._idx + 1) % len(self._frames)
        self._job = self.after(delay, self._tick)

def _extract_last_frame(video_path):
    try:
        tmp = os.path.join(tempfile.gettempdir(), 'ultra_wink_still.png')
        cmd = [FFMPEG_EXE, '-y', '-sseof', '-0.1', '-i', video_path,
               '-vframes', '1', '-q:v', '2', tmp]
        kwargs = {}
        if os.name == 'nt' and hasattr(subprocess, 'CREATE_NO_WINDOW'):
            kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       check=False, **kwargs)
        if os.path.exists(tmp):
            return Image.open(tmp).copy()
    except Exception:
        pass
    return None

# -----------------------------
# Tkinter GUI
# -----------------------------
class ultraCompressorApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"{APP_NAME} — {APP_VERSION}")
        
        self.resizable(False, False)

        try:
            ico = resource_path('icons/ultra.ico')
            if os.path.exists(ico):
                self.iconbitmap(ico)
            else:
                ico_wd = os.path.join(os.getcwd(), 'ultra.ico')
                if os.path.exists(ico_wd):
                    self.iconbitmap(ico_wd)
        except Exception:
            pass

        self.style = ttk.Style(self)
        try:
            self.style.theme_use('clam')
        except:
            pass

        self.style.configure("TFrame", background=COLORS['bg_main'])
        self.style.configure("TLabel", background=COLORS['bg_main'], foreground=COLORS['text'], font=('Segoe UI', 10))
        self.style.configure("Header.TLabel", font=('Segoe UI', 21, 'bold'), background=COLORS['bg_main'], foreground=COLORS['text'])
        self.style.configure("Subheader.TLabel", font=('Segoe UI', 9), background=COLORS['bg_main'], foreground=COLORS['text_muted'])
        self.style.configure("Muted.TLabel", font=('Segoe UI', 9), background=COLORS['bg_main'], foreground=COLORS['text_muted'])

        self.style.configure("CardLabel.TLabel", background=COLORS['bg_card'], foreground=COLORS['text'], font=('Segoe UI', 10))
        self.style.configure("CardMuted.TLabel", background=COLORS['bg_card'], foreground=COLORS['text_muted'], font=('Segoe UI', 9))

        self.style.configure("TLabelframe", background=COLORS['bg_card'], bordercolor=COLORS['border'],
                              lightcolor=COLORS['border'], darkcolor=COLORS['border'], relief='solid', borderwidth=1)
        self.style.configure("TLabelframe.Label", background=COLORS['bg_main'], foreground=COLORS['text_muted'],
                              font=('Segoe UI', 9, 'bold'))

        self.style.configure("TEntry", fieldbackground=COLORS['bg_textbox'], foreground=COLORS['text'],
                              bordercolor=COLORS['border_strong'], lightcolor=COLORS['border_strong'],
                              darkcolor=COLORS['border_strong'], insertcolor=COLORS['text'], padding=6)
        self.style.map("TEntry", bordercolor=[('focus', COLORS['accent'])])

        self.style.configure("Accent.TButton", background=COLORS['accent'], foreground='#FFFFFF',
                              font=('Segoe UI', 10, 'bold'), padding=(18, 9), borderwidth=0)
        self.style.map("Accent.TButton",
                        background=[('disabled', COLORS['border']), ('pressed', COLORS['accent_active']),
                                    ('active', COLORS['accent_hover'])],
                        foreground=[('disabled', COLORS['text_muted'])])

        self.style.configure("Gold.TButton", background=COLORS['gold'], foreground=COLORS['text'],
                              font=('Segoe UI', 9, 'bold'), padding=(12, 7), borderwidth=0)
        self.style.map("Gold.TButton", background=[('pressed', COLORS['gold_active']), ('active', COLORS['gold_hover'])])

        self.style.configure("Secondary.TButton", background=COLORS['bg_card_alt'], foreground=COLORS['text'],
                              font=('Segoe UI', 10), padding=(16, 8), borderwidth=1,
                              bordercolor=COLORS['border_strong'])
        self.style.map("Secondary.TButton",
                        background=[('disabled', COLORS['bg_card_alt']), ('active', COLORS['border'])],
                        foreground=[('disabled', COLORS['text_muted'])])

        self.style.configure("TCheckbutton", background=COLORS['bg_card'], foreground=COLORS['text'], font=('Segoe UI', 10))
        self.style.map("TCheckbutton", background=[('active', COLORS['bg_card'])])

        self.style.configure("Horizontal.TProgressbar", troughcolor=COLORS['bg_card_alt'], background=COLORS['accent'],
                              bordercolor=COLORS['bg_card_alt'], lightcolor=COLORS['accent'],
                              darkcolor=COLORS['accent'], thickness=14)

        self.style.configure("Percent.TLabel", background=COLORS['bg_card'], foreground=COLORS['accent'],
                              font=('Segoe UI', 12, 'bold'))

        self.style.configure("TNotebook", background=COLORS['bg_main'], borderwidth=0, tabmargins=(0, 4, 0, 0))
        self.style.configure("TNotebook.Tab", background=COLORS['bg_card_alt'], foreground=COLORS['text_muted'],
                              font=('Segoe UI', 10, 'bold'), padding=(18, 9), borderwidth=0)
        self.style.map("TNotebook.Tab",
                        background=[('selected', COLORS['bg_card'])],
                        foreground=[('selected', COLORS['text'])])

        self.queue = queue.Queue()
        prefs = load_prefs()

        self.input_path = tk.StringVar()
        self.output_path = tk.StringVar()
        self.target_mb = tk.DoubleVar(value=9.99)
        self.keep_audio = tk.BooleanVar(value=prefs['keep_audio'])
        self.output_suffix = tk.StringVar(value=prefs['output_suffix'])
        self.show_anims = tk.BooleanVar(value=prefs['show_anims'])
        self.debug_mode = tk.BooleanVar(value=prefs.get('debug_mode', False))
        self.use_cuda = tk.BooleanVar(value=prefs.get('use_cuda', False))
        self.cuda_device = tk.StringVar(value=prefs.get('cuda_device', ''))
        self.cuda_device_label = tk.StringVar(value='')
        self._cuda_devices = []
        
        self.progress_pct_var = tk.StringVar(value='')
        self.eta_var = tk.StringVar(value='')

        self._worker = None
        self._stop_event = None

        self._build_ui()
        self._toggle_anim_visibility()
        self._toggle_log_visibility()
        self._toggle_cuda()
        self._update_window_size()          # <-- set initial geometry

        self.output_suffix.trace_add('write', lambda *a: self._apply_suffix_to_output())
        self.protocol('WM_DELETE_WINDOW', self._on_close)
        self.after(100, self._process_queue)

    def _update_window_size(self):
        """Adjust window height based on debug_mode visibility."""
        height = 745 if self.debug_mode.get() else 710
        self.geometry(f"900x{height}")

    def _build_ui(self):
        outer = ttk.Frame(self, padding=(22, 18, 22, 16))
        outer.pack(fill='both', expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(2, weight=1)

        header = ttk.Frame(outer)
        header.grid(row=0, column=0, sticky='ew')
        header.columnconfigure(0, weight=1)
        ttk.Label(header, text=APP_NAME, style='Header.TLabel').grid(row=0, column=0, sticky='w')
        ttk.Label(header, text=f"{APP_VERSION} • by {APP_AUTHOR}", style='Subheader.TLabel').grid(row=0, column=1, sticky='e')

        strip = tk.Frame(outer, bg=COLORS['bg_main'])
        strip.grid(row=1, column=0, sticky='ew', pady=(10, 16))
        strip.columnconfigure(0, weight=3)
        strip.columnconfigure(1, weight=1)
        tk.Frame(strip, height=4, bg=COLORS['accent'], bd=0, highlightthickness=0).grid(row=0, column=0, sticky='ew')
        tk.Frame(strip, height=4, bg=COLORS['gold'], bd=0, highlightthickness=0).grid(row=0, column=1, sticky='ew', padx=(3, 0))

        self.notebook = ttk.Notebook(outer)
        self.notebook.grid(row=2, column=0, sticky='nsew')

        self.tab_compress = ttk.Frame(self.notebook, padding=(4, 14, 4, 4))
        self.tab_prefs = ttk.Frame(self.notebook, padding=(4, 14, 4, 4))
        self.notebook.add(self.tab_compress, text="Compress")
        self.notebook.add(self.tab_prefs, text="Preferences")

        self._build_compress_tab(self.tab_compress)
        self._build_preferences_tab(self.tab_prefs)

        footer = ttk.Frame(outer)
        footer.grid(row=3, column=0, sticky='ew', pady=(12, 0))
        ttk.Label(footer, text=f'{APP_NAME} {APP_VERSION} • by {APP_AUTHOR}', style='Muted.TLabel').pack(side='left')

    def _build_compress_tab(self, tab):
        tab.columnconfigure(0, weight=1)

        files_card = ttk.LabelFrame(tab, text="  Source & Output  ", padding=16)
        files_card.grid(row=0, column=0, sticky='ew', pady=(0, 14))
        files_card.columnconfigure(1, weight=1)

        ttk.Label(files_card, text="Source video", style='CardLabel.TLabel').grid(row=0, column=0, sticky='w')
        ttk.Entry(files_card, textvariable=self.input_path).grid(row=0, column=1, sticky='ew', padx=(12, 10))
        ttk.Button(files_card, text="Browse...", command=self.pick_input, style='Gold.TButton').grid(row=0, column=2)

        ttk.Label(files_card, text="Output file", style='CardLabel.TLabel').grid(row=1, column=0, sticky='w', pady=(12, 0))
        ttk.Entry(files_card, textvariable=self.output_path).grid(row=1, column=1, sticky='ew', padx=(12, 10), pady=(12, 0))
        ttk.Button(files_card, text="Save as...", command=self.pick_output, style='Gold.TButton').grid(row=1, column=2, pady=(12, 0))

        settings_card = ttk.LabelFrame(tab, text="  Settings  ", padding=16)
        settings_card.grid(row=1, column=0, sticky='ew', pady=(0, 16))
        settings_card.columnconfigure(3, weight=1)

        ttk.Label(settings_card, text="Target size", style='CardLabel.TLabel').grid(row=0, column=0, sticky='w')
        ttk.Entry(settings_card, textvariable=self.target_mb, width=10).grid(row=0, column=1, sticky='w', padx=(12, 6))
        ttk.Label(settings_card, text="MB", style='CardMuted.TLabel').grid(row=0, column=2, sticky='w')

        ttk.Checkbutton(settings_card, text="Keep original audio (copy)", variable=self.keep_audio).grid(
            row=1, column=0, columnspan=4, sticky='w', pady=(14, 0))

        actions = ttk.Frame(tab)
        actions.grid(row=2, column=0, sticky='ew', pady=(0, 16))
        self.start_btn = ttk.Button(actions, text="Compress", style="Accent.TButton", command=self.start)
        self.start_btn.pack(side='left')
        self.cancel_btn = ttk.Button(actions, text="Cancel", style="Secondary.TButton", command=self.cancel, state="disabled")
        self.cancel_btn.pack(side='left', padx=(10, 0))

        progress_card = ttk.LabelFrame(tab, text="  Progress  ", padding=16)
        progress_card.grid(row=3, column=0, sticky='ew', pady=(0, 16))
        progress_card.columnconfigure(0, weight=0)
        progress_card.columnconfigure(1, weight=1)
        tab.rowconfigure(3, weight=0)

        self._anim_frame = tk.Frame(progress_card, bg=COLORS['bg_card'], width=ANIM_BOX[0], height=ANIM_BOX[1])
        self._anim_frame.grid(row=0, column=0, rowspan=3, sticky='ns', padx=(0, 16))
        self._anim_frame.grid_propagate(False)
        self._anim_player = AnimPlayer(self._anim_frame, bg=COLORS['bg_card'], bd=0, highlightthickness=0)
        self._anim_player.place(relx=0.5, rely=0.5, anchor='center')

        self.progress_var = tk.DoubleVar(value=0)
        bar_frame = tk.Frame(progress_card, bg=COLORS['bg_card'])
        bar_frame.grid(row=0, column=1, sticky='nsew')
        bar_frame.columnconfigure(0, weight=1)
        bar_frame.rowconfigure(3, weight=1)
        
        ttk.Progressbar(bar_frame, maximum=100, variable=self.progress_var).grid(row=0, column=0, sticky='ew')
        ttk.Label(bar_frame, textvariable=self.progress_pct_var, style='Percent.TLabel').grid(row=1, column=0, sticky='w', pady=(6, 0))
        ttk.Label(bar_frame, textvariable=self.eta_var, style='CardMuted.TLabel').grid(row=2, column=0, sticky='w', pady=(2, 0))
        
        self.log_frame = ttk.Frame(bar_frame)

        mono_font = ('Consolas', 9) if sys.platform.startswith('win') else (
            ('Menlo', 9) if sys.platform == 'darwin' else ('DejaVu Sans Mono', 9))
        
        self.log_box = tk.Text(
            self.log_frame, height=5, width=1, bg=COLORS['bg_card_alt'], fg=COLORS['text'],
            relief='flat', borderwidth=0, font=mono_font, wrap='word',
            state='disabled', cursor='arrow', padx=6, pady=6
        )
        self.log_scrollbar = ttk.Scrollbar(self.log_frame, orient='vertical', command=self.log_box.yview)
        self.log_box.configure(yscrollcommand=self.log_scrollbar.set)
        
        self.log_box.pack(side='left', fill='both', expand=True)
        self.log_scrollbar.pack(side='right', fill='y')

        progress_card.rowconfigure(0, weight=1)
        progress_card.rowconfigure(1, weight=0)
        progress_card.rowconfigure(2, weight=1)

        self._anim_paths = {
            'sidescroller': resource_path('anims/01.gif'),
            'spin':         resource_path('anims/02.gif'),
            'happy':        resource_path('anims/03.gif'),
            'wink':         resource_path('anims/04.mp4'),
        }
        self._wink_still = None
        self._last_anim = None
        threading.Thread(target=self._preload_wink_still, daemon=True).start()

    def _build_preferences_tab(self, tab):
        tab.columnconfigure(0, weight=1)

        output_card = ttk.LabelFrame(tab, text="  Output  ", padding=16)
        output_card.grid(row=0, column=0, sticky='ew', pady=(0, 14))
        output_card.columnconfigure(1, weight=1)

        ttk.Label(output_card, text="Output filename suffix", style='CardLabel.TLabel').grid(row=0, column=0, sticky='w')
        ttk.Entry(output_card, textvariable=self.output_suffix, width=16).grid(row=0, column=1, sticky='w', padx=(12, 0))
        ttk.Label(output_card, text="e.g. \"_ultra\" → myvideo_ultra.mp4. Applied when you browse for a new source video.",
                  style='CardMuted.TLabel').grid(row=1, column=0, columnspan=2, sticky='w', pady=(8, 0))

        interface_card = ttk.LabelFrame(tab, text="  Interface  ", padding=16)
        interface_card.grid(row=1, column=0, sticky='ew')
        ttk.Checkbutton(interface_card, text="Show animations", variable=self.show_anims,
                        command=self._toggle_anim_visibility).grid(row=0, column=0, sticky='w')
        
        ttk.Checkbutton(interface_card, text="Show debug log", variable=self.debug_mode,
                        command=self._toggle_log_visibility).grid(row=1, column=0, sticky='w', pady=(4, 0))
        
        ttk.Label(interface_card, text="Changes apply immediately.",
                  style='CardMuted.TLabel').grid(row=2, column=0, sticky='w', pady=(8, 0))

        hw_card = ttk.LabelFrame(tab, text="  Hardware Acceleration  ", padding=16)
        hw_card.grid(row=2, column=0, sticky='ew', pady=(14, 0))
        hw_card.columnconfigure(1, weight=1)

        ttk.Checkbutton(hw_card, text="Use NVIDIA CUDA encoding (NVENC)", variable=self.use_cuda,
                        command=self._toggle_cuda).grid(row=0, column=0, columnspan=2, sticky='w')

        ttk.Label(hw_card, text="CUDA device", style='CardLabel.TLabel').grid(row=1, column=0, sticky='w', pady=(10, 0))
        self.cuda_device_combo = ttk.Combobox(hw_card, textvariable=self.cuda_device_label,
                                               state='disabled', width=34)
        self.cuda_device_combo.grid(row=1, column=1, sticky='w', padx=(12, 0), pady=(10, 0))
        self.cuda_device_combo.bind('<<ComboboxSelected>>', self._on_cuda_device_selected)

        ttk.Label(hw_card, text="Uses the GPU for compression, much faster but often has to run twice. Also puts some strain on your GPU.",
                  style='CardMuted.TLabel').grid(row=2, column=0, columnspan=2, sticky='w', pady=(8, 0))

    def _toggle_anim_visibility(self):
        if self.show_anims.get():
            self._anim_frame.grid(row=0, column=0, rowspan=3, sticky='ns', padx=(0, 16))
        else:
            self._anim_frame.grid_remove()
            self._anim_player.clear()
            self._last_anim = 'none'

    def _toggle_log_visibility(self):
        if self.debug_mode.get():
            self.log_frame.grid(row=3, column=0, sticky='ew', pady=(6, 0))
        else:
            self.log_frame.grid_remove()
        self._update_window_size()          # <-- resize when toggled

    def _toggle_cuda(self):
        if self.use_cuda.get():
            if not ffmpeg_has_nvenc():
                messagebox.showerror(
                    "NVENC not available",
                    "This build of ffmpeg doesn't include NVIDIA NVENC support.\n"
                    "CUDA encoding has been turned back off."
                )
                self.use_cuda.set(False)
                self._cuda_devices = []
                self.cuda_device_combo['values'] = []
                self.cuda_device_label.set('')
                self.cuda_device_combo.config(state='disabled')
                return

            devices = list_cuda_devices()
            self._cuda_devices = devices
            if not devices:
                messagebox.showerror(
                    "No CUDA devices found",
                    "No NVIDIA GPU was detected (nvidia-smi not found, or it returned no devices).\n"
                    "CUDA encoding has been turned back off."
                )
                self.use_cuda.set(False)
                self.cuda_device_combo['values'] = []
                self.cuda_device_label.set('')
                self.cuda_device_combo.config(state='disabled')
                return

            labels = [f"{idx}: {name}" for idx, name in devices]
            self.cuda_device_combo['values'] = labels
            saved = self.cuda_device.get()
            match_label = next((l for l in labels if l.startswith(f"{saved}:")), labels[0])
            self.cuda_device_label.set(match_label)
            self.cuda_device.set(match_label.split(':', 1)[0].strip())
            self.cuda_device_combo.config(state='readonly')
        else:
            self._cuda_devices = []
            self.cuda_device_combo['values'] = []
            self.cuda_device_label.set('')
            self.cuda_device_combo.config(state='disabled')

    def _on_cuda_device_selected(self, event=None):
        label = self.cuda_device_label.get()
        if ':' in label:
            self.cuda_device.set(label.split(':', 1)[0].strip())

    def _preload_wink_still(self):
        self._wink_still = _extract_last_frame(self._anim_paths['wink'])

    def _update_anim(self, pct):
        if not self.show_anims.get():
            return
        if pct <= 0:
            if self._last_anim != 'none':
                self._anim_player.clear()
                self._last_anim = 'none'
        elif pct < 33:
            if self._last_anim != 'sidescroller':
                self._anim_player.load_gif(self._anim_paths['sidescroller'])
                self._last_anim = 'sidescroller'
        elif pct < 67:
            if self._last_anim != 'spin':
                self._anim_player.load_gif(self._anim_paths['spin'])
                self._last_anim = 'spin'
        elif pct < 100:
            if self._last_anim != 'happy':
                self._anim_player.load_gif(self._anim_paths['happy'])
                self._last_anim = 'happy'
        else:
            if self._last_anim != 'wink':
                self._last_anim = 'wink'
                self._play_wink_then_freeze()

    def _play_wink_then_freeze(self):
        def _run():
            import io
            try:
                kwargs = {}
                if os.name == 'nt' and hasattr(subprocess, 'CREATE_NO_WINDOW'):
                    kwargs['creationflags'] = subprocess.CREATE_NO_WINDOW
                cmd = [FFMPEG_EXE, '-i', self._anim_paths['wink'],
                       '-vf', 'fps=25', '-f', 'image2pipe', '-vcodec', 'png', '-']
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **kwargs)
                raw = proc.stdout.read()
                proc.wait()
                IEND = b'\x49\x45\x4e\x44\xae\x42\x60\x82'
                frames = []
                pos = 0
                while True:
                    end = raw.find(IEND, pos)
                    if end == -1:
                        break
                    end += len(IEND)
                    frames.append(raw[pos:end])
                    pos = end
            except Exception:
                frames = []

            if not frames:
                if self._wink_still:
                    self.after(0, lambda: self._anim_player.show_still(self._wink_still))
                return

            import io
            pil_frames = []
            for raw in frames:
                try:
                    pil_frames.append(Image.open(io.BytesIO(raw)).copy())
                except Exception:
                    pass

            delay_ms = 40
            self._anim_player.stop()

            def _show_frame(i):
                if self._last_anim != 'wink':
                    return
                if i < len(pil_frames):
                    try:
                        tk_img = ImageTk.PhotoImage(_fit_image(pil_frames[i].copy()))
                        self._anim_player._still = tk_img
                        self._anim_player.config(image=tk_img)
                    except Exception:
                        pass
                    self.after(delay_ms, lambda: _show_frame(i + 1))
                else:
                    if pil_frames:
                        try:
                            tk_img = ImageTk.PhotoImage(_fit_image(pil_frames[-1].copy()))
                            self._anim_player._still = tk_img
                            self._anim_player.config(image=tk_img)
                        except Exception:
                            pass

            self.after(0, lambda: _show_frame(0))

        threading.Thread(target=_run, daemon=True).start()

    def pick_input(self):
        p = filedialog.askopenfilename(title="Select video", filetypes=VIDEO_FILETYPES)
        if not p:
            return
        ext = os.path.splitext(p)[1].lower()
        if ext not in VIDEO_EXTENSIONS:
            messagebox.showerror("Unsupported file", f"'{ext or 'that file'}' isn't a supported video type.\nPlease choose a video file.")
            return
        self.input_path.set(p)
        self._apply_suffix_to_output()

    def _apply_suffix_to_output(self):
        inp = self.input_path.get().strip()
        if not inp:
            return
        base = os.path.splitext(os.path.basename(inp))[0]
        suffix = self.output_suffix.get().strip() or "_ultra"
        self.output_path.set(os.path.join(os.path.dirname(inp), base + suffix + ".mp4"))

    def pick_output(self):
        p = filedialog.asksaveasfilename(defaultextension=".mp4", initialfile=f"output{self.output_suffix.get().strip() or '_ultra'}.mp4")
        if p:
            self.output_path.set(p)

    def _enqueue(self, tag, data):
        try:
            self.queue.put((tag, data))
        except Exception:
            pass

    def _log_inline(self, msg):
        ts = time.strftime("%H:%M:%S")
        self._enqueue('log', f"{ts} ‣ {msg}\n")

    def start(self):
        inp = self.input_path.get().strip()
        out = self.output_path.get().strip()

        if not os.path.isfile(inp):
            messagebox.showerror("Error", "Please choose a valid input video file.")
            return

        if not out:
            messagebox.showerror("Error", "Please choose an output path.")
            return

        try:
            target = float(self.target_mb.get())
        except:
            messagebox.showerror("Error", "Target size must be a number.")
            return

        self.progress_var.set(0)
        self.progress_pct_var.set('')
        if self.show_anims.get():
            self._anim_player.clear()
        self._last_anim = 'none'
        self.log_box.config(state='normal')
        self.log_box.delete('1.0', 'end')
        self.log_box.config(state='disabled')

        self.start_btn.config(state="disabled")
        self.cancel_btn.config(state="normal")

        self._log_inline(f"Began compression: Targeting {target} MB. Keeping audio: {self.keep_audio.get()}. CUDA: {self.use_cuda.get()}")

        self._stop_event = threading.Event()
        self._worker = threading.Thread(target=self._run_thread, args=(inp, out, target), daemon=True)
        self._worker.start()
        self.after(100, self._process_queue)

    def _run_thread(self, inp, out, target_mb):
        target_bytes = bytes_from_mb(target_mb)
        success, info = compress_to_target(inp, out, target_bytes, lambda p: self._enqueue('progress', p), lambda m: self._enqueue('log', m), stop_event=self._stop_event, keep_audio=self.keep_audio.get(), eta_cb=lambda e: self._enqueue('eta', e), use_cuda=self.use_cuda.get(), cuda_device=self.cuda_device.get() or None)

        if success:
            self._enqueue('done', info)
        else:
            self._enqueue('error', info)

    def cancel(self):
        if self._stop_event:
            self._stop_event.set()
            self._log_inline("Task cancelled by user.")

    def _on_close(self):
        save_prefs({
            'keep_audio': self.keep_audio.get(),
            'output_suffix': self.output_suffix.get(),
            'show_anims': self.show_anims.get(),
            'debug_mode': self.debug_mode.get(),
            'use_cuda': self.use_cuda.get(),
            'cuda_device': self.cuda_device.get(),
        })
        self.destroy()

    def _finish(self):
        self.start_btn.config(state="normal")
        self.cancel_btn.config(state="disabled")

    def _process_queue(self):
        try:
            while True:
                tag, data = self.queue.get_nowait()
                if tag == 'log':
                    try:
                        self.log_box.config(state='normal')
                        self.log_box.insert('end', data)
                        self.log_box.see('end')
                        self.log_box.config(state='disabled')
                    except:
                        pass
                elif tag == 'progress':
                    try:
                        val = float(data)
                        self.progress_var.set(val)
                        if val > 0:
                            self.progress_pct_var.set(f"{val:.0f}%")
                        self._update_anim(val)
                    except Exception:
                        pass
                elif tag == 'eta':
                    try:
                        self.eta_var.set(data or '')
                    except:
                        pass
                elif tag == 'done':
                    messagebox.showinfo('Done', f'Saved: {data}')
                    self._finish()
                elif tag == 'error':
                    messagebox.showerror('Error', data)
                    self._finish()
                self.queue.task_done()
        except queue.Empty:
            pass
        self.after(150, self._process_queue)

# -----------------------------
# Entry point
# -----------------------------
if __name__ == "__main__":
    app = ultraCompressorApp()
    app.mainloop()