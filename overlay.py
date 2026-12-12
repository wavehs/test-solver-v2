import ctypes
import logging
import queue
import sys
import tkinter as tk

from config_manager import load_config

logger = logging.getLogger(__name__)

GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_NOACTIVATE = 0x08000000

ERROR_COLOR = "#FF4444"
READY_COLOR = "#00FF00"
IDLE_COLOR = "gray"
HEADER_COLOR = "#AAAAAA"
HEADER_SEPARATOR = "\u00b7"  # middle dot

MAX_WRAP_PX = 600


def _set_dpi_awareness():
    """Make the process DPI-aware before any Tk window is created.

    On 125%/150% scaling this keeps winfo_screenwidth()/geometry in physical
    pixels, so the overlay position and offsets are correct.
    """
    if sys.platform != "win32":
        return
    try:
        result = ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
        if result != 0:
            raise OSError(result, "SetProcessDpiAwareness failed")
        logger.debug("DPI awareness set via shcore.SetProcessDpiAwareness(2).")
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
            logger.debug("DPI awareness set via user32.SetProcessDPIAware().")
        except Exception as exc:
            logger.warning("Could not set DPI awareness: %s", exc)


# Must happen at import time, before Tk() is instantiated.
_set_dpi_awareness()


class Overlay:
    def __init__(self):
        self.root = tk.Tk()
        self.root.withdraw()  # Hide initially

        self.config = load_config()

        # Window setup
        self.root.overrideredirect(True)  # No borders
        self.root.attributes("-topmost", True)  # Always on top

        # Apply Opacity
        self.opacity = self.config.get("overlay_opacity", 0.8)

        if sys.platform == "win32":
            self.root.attributes("-transparentcolor", "white")  # White will be transparent
            self.bg_color = "white"
            self.root.attributes("-alpha", self.opacity)
        else:
            # Linux/Other - fallback (no per-pixel transparency available)
            self.root.attributes("-alpha", self.opacity)
            self.bg_color = "white"

        # Frame to hold everything
        self.frame = tk.Frame(self.root, bg=self.bg_color)
        self.frame.pack()

        # Size Settings
        self.size = self.config.get("overlay_size", 12)

        # Canvas for Status Indicator (Circle)
        self.canvas = tk.Canvas(
            self.frame,
            width=self.size,
            height=self.size,
            bg=self.bg_color,
            highlightthickness=0,
        )
        self.canvas.pack(side="left", anchor="n")

        # Draw circle based on size
        padding = 1
        self.indicator = self.canvas.create_oval(
            padding, padding, self.size - padding, self.size - padding,
            fill=IDLE_COLOR, outline="",
        )

        # Text block (header + body), hidden by default
        font_size = self.config.get("overlay_font_size", 12)
        text_color = self.config.get("overlay_text_color", "#00FF00")

        self.text_frame = tk.Frame(self.frame, bg=self.bg_color)

        self.header_label = tk.Label(
            self.text_frame,
            text="",
            font=("Arial", max(8, font_size - 2)),
            fg=HEADER_COLOR,
            bg=self.bg_color,
            justify="left",
            anchor="w",
        )
        self.header_label.pack(side="top", anchor="w")

        self.body_label = tk.Label(
            self.text_frame,
            text="",
            font=("Arial", font_size, "bold"),
            fg=text_color,
            bg=self.bg_color,
            justify="left",
            anchor="w",
        )
        self.body_label.pack(side="top", anchor="w")

        self.current_answer = None
        self.status = "IDLE"  # IDLE, LOADING, READY, ERROR
        self.is_error = False
        self.is_alt_pressed = False
        self.text_visible = False
        self.exiting = False
        self.loading_angle = 0
        self.animation_job = None

        # Initial Position
        self.update_position()
        self.root.deiconify()
        self.set_click_through()

        logger.debug("Overlay initialized with Status Indicator.")

    # ------------------------------------------------------------------ #
    # Positioning
    # ------------------------------------------------------------------ #
    def update_position(self):
        self.root.update_idletasks()

        screen_width = self.root.winfo_screenwidth()
        screen_height = self.root.winfo_screenheight()

        position_mode = self.config.get("overlay_position", "Top-Right")
        offset_x = self.config.get("overlay_offset_x", 50)
        offset_y = self.config.get("overlay_offset_y", 20)

        width = max(self.frame.winfo_reqwidth(), self.root.winfo_reqwidth())
        height = max(self.frame.winfo_reqheight(), self.root.winfo_reqheight())

        if position_mode == "Top-Right":
            x_pos = screen_width - width - offset_x
            y_pos = offset_y
        elif position_mode == "Top-Left":
            x_pos = offset_x
            y_pos = offset_y
        elif position_mode == "Bottom-Right":
            x_pos = screen_width - width - offset_x
            y_pos = screen_height - height - offset_y
        elif position_mode == "Bottom-Left":
            x_pos = offset_x
            y_pos = screen_height - height - offset_y
        else:
            x_pos = screen_width - width - offset_x
            y_pos = offset_y

        # Clamp so the window never leaves the screen (long answers).
        x_pos = max(0, min(int(x_pos), max(0, screen_width - width)))
        y_pos = max(0, min(int(y_pos), max(0, screen_height - height)))

        self.root.geometry(f"+{x_pos}+{y_pos}")

    # ------------------------------------------------------------------ #
    # Status / text state
    # ------------------------------------------------------------------ #
    def set_status(self, status):
        self.status = status
        logger.debug("Status changed to: %s", status)

        if status == "IDLE":
            self.canvas.itemconfig(self.indicator, fill=IDLE_COLOR)
            self.stop_loading_animation()
            if self.is_error:
                self.is_error = False
                self.header_label.config(text="")
                self.body_label.config(text="")
            self.hide_text()

        elif status == "LOADING":
            self.start_loading_animation()
            self.is_error = False
            self.hide_text()

        elif status == "READY":
            self.stop_loading_animation()
            self.canvas.itemconfig(self.indicator, fill=READY_COLOR)  # Green
            if self.is_alt_pressed:
                self.show_text()

    def set_answer(self, payload):
        if isinstance(payload, dict):
            text = payload.get("text", "") or ""
            model = payload.get("model", "") or ""
            elapsed_ms = payload.get("elapsed_ms", 0) or 0
        else:
            # Backwards compatible with a plain string.
            text = str(payload)
            model = ""
            elapsed_ms = 0

        try:
            seconds = int(elapsed_ms) / 1000.0
        except (TypeError, ValueError):
            seconds = 0.0

        self.current_answer = {
            "text": text,
            "model": model,
            "elapsed_ms": elapsed_ms,
        }
        self.is_error = False

        header_model = model or "\u2014"
        self.header_label.config(
            text=f"{header_model} {HEADER_SEPARATOR} {seconds:.1f}s"
        )
        self.body_label.config(text=text)

        self.set_status("READY")

    def set_error(self, reason):
        reason = str(reason or "unknown")
        # ai_client may send a ready-made "Err: ..." explanation or a short code.
        body_text = reason if reason.lower().startswith("err:") else f"Err: {reason}"
        self.current_answer = None
        self.is_error = True
        self.stop_loading_animation()
        self.status = "ERROR"

        self.canvas.itemconfig(self.indicator, fill=ERROR_COLOR)
        self.header_label.config(text="\u2014")
        self.body_label.config(text=body_text)

        # Errors must be visible immediately, not only while reveal is held.
        self.show_text()

    def toggle_text_visibility(self):
        if self.is_alt_pressed and self.status in ("READY", "ERROR"):
            self.show_text()
        else:
            self.hide_text()

    def _wrap_length(self):
        screen_width = self.root.winfo_screenwidth()
        return int(max(240, min(MAX_WRAP_PX, screen_width * 0.5)))

    def show_text(self):
        if not self.text_visible:
            wrap = self._wrap_length()
            self.header_label.config(wraplength=wrap)
            self.body_label.config(wraplength=wrap)
            self.text_frame.pack(side="left", anchor="n", padx=(10, 0))
            self.text_visible = True
        # Adjust window size/position to fit text
        self.root.update_idletasks()
        self.update_position()

    def hide_text(self):
        if self.text_visible:
            self.text_frame.pack_forget()
            self.text_visible = False
        # Reset position to just the circle
        self.update_position()

    # ------------------------------------------------------------------ #
    # Loading animation
    # ------------------------------------------------------------------ #
    def start_loading_animation(self):
        if self.animation_job:
            return
        self.animate_loading()

    def stop_loading_animation(self):
        if self.animation_job:
            self.root.after_cancel(self.animation_job)
            self.animation_job = None

    def animate_loading(self):
        colors = ["#CCCCCC", "#AAAAAA", "#888888", "#666666", "#888888", "#AAAAAA"]
        color = colors[int(self.loading_angle) % len(colors)]
        self.canvas.itemconfig(self.indicator, fill=color)
        self.loading_angle += 0.5
        self.animation_job = self.root.after(100, self.animate_loading)

    # ------------------------------------------------------------------ #
    # Input / platform
    # ------------------------------------------------------------------ #
    def set_alt_pressed(self, pressed):
        pressed = bool(pressed)
        if self.is_alt_pressed != pressed:
            self.is_alt_pressed = pressed
            self.toggle_text_visibility()

    def set_click_through(self):
        if sys.platform != "win32":
            return
        try:
            user32 = ctypes.windll.user32
            win_id = self.root.winfo_id()
            hwnd = user32.GetParent(win_id) or win_id
            style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            style = style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, style)
            logger.debug("Windows click-through enabled (layered/transparent/noactivate).")
        except Exception as e:
            logger.error(f"Could not set click-through: {e}")

    # ------------------------------------------------------------------ #
    # Queue / lifecycle
    # ------------------------------------------------------------------ #
    def handle_event(self, action, data):
        if action == "status":
            self.set_status(data)
        elif action == "answer":
            self.set_answer(data)
        elif action == "error":
            self.set_error(data)
        elif action == "alt":
            self.set_alt_pressed(data)
        elif action == "exit":
            self.exiting = True
            self.root.quit()

    def listen_to_queue(self, q):
        try:
            while True:
                action, data = q.get_nowait()
                self.handle_event(action, data)
        except queue.Empty:
            pass
        finally:
            if not self.exiting:
                self.root.after(50, self.listen_to_queue, q)

    def run(self):
        self.root.mainloop()


def main():
    from logging_setup import setup_logging, install_tk_exception_hook

    setup_logging("overlay-preview")
    app = Overlay()
    install_tk_exception_hook(app.root)
    # For preview, show some dummy text
    app.set_answer({"text": "Preview Text", "model": "preview", "elapsed_ms": 1800})
    app.run()


if __name__ == "__main__":
    main()
