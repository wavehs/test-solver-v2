import logging

from logging_setup import setup_logging, log_config_snapshot, install_tk_exception_hook

# Логи включаем до тяжёлых импортов: если не хватит customtkinter/pynput,
# причина окажется в logs/error.log, а не исчезнет вместе с окном.
setup_logging("launcher")

import customtkinter as ctk
import tkinter as tk
from tkinter import messagebox, colorchooser
import os
import subprocess
import sys
import threading
from pynput import keyboard
from config_manager import load_config, save_config

logger = logging.getLogger(__name__)

# Set theme
ctk.set_appearance_mode("System")
ctk.set_default_color_theme("blue")

DEFAULT_MODEL = "deepseek-v4.1-flash"
DEFAULT_ACCURACY_MODEL = "claude-haiku-5-5"
MODIFIER_KEYS = {"<ctrl>", "<alt>", "<shift>", "<cmd>"}

# One click sets both model and effort. Keep the fast options first:
# heavy-reasoning models can spend 40+ seconds thinking before answering.
PRESETS = [
    ("Fast: hy4-flash, no reasoning", "hy4-flash", "none"),
    ("Balanced: glm-5.3-flash, low", "glm-5.3-flash", "low"),
    ("Accurate: deepseek-v4.1-flash, high", "deepseek-v4.1-flash", "high"),
    ("Custom", None, None),
]


class Launcher(ctk.CTk):
    """Launcher window: edit settings, test the API and start the worker."""

    def __init__(self):
        super().__init__()
        install_tk_exception_hook(self)

        self.title("AI Assistant Launcher")
        self.geometry("680x740")
        self.minsize(620, 680)

        self.config = load_config()
        log_config_snapshot(logger, self.config)
        self.recording_active = False
        self.record_session = 0
        self.current_keys = set()
        self.listener = None
        self.preview_process = None

        # Model catalog state, filled in the background.
        self.model_infos = {}
        self.model_label_to_id = {}
        self.model_id_to_label = {}

        # Register the close handler before any widget can be destroyed.
        self.protocol("WM_DELETE_WINDOW", self.on_close)

        # Grid layout
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=0)  # Title
        self.grid_rowconfigure(1, weight=1)  # Tabs
        self.grid_rowconfigure(2, weight=0)  # Launch button
        self.grid_rowconfigure(3, weight=0)  # Footer

        # Title
        self.frame_title = ctk.CTkFrame(self, fg_color="transparent")
        self.frame_title.grid(row=0, column=0, padx=20, pady=(20, 10), sticky="ew")

        self.lbl_title = ctk.CTkLabel(self.frame_title, text="Desktop AI Assistant", font=("Roboto Medium", 24))
        self.lbl_title.pack()

        # Tab view
        self.tabview = ctk.CTkTabview(self)
        self.tabview.grid(row=1, column=0, padx=20, pady=10, sticky="nsew")

        self.tab_general = self.tabview.add("General")
        self.tab_overlay = self.tabview.add("Overlay")

        self.setup_general_tab()
        self.setup_overlay_tab()

        # Launch button
        self.btn_launch = ctk.CTkButton(self, text="Launch (Hidden Mode)", command=self.on_launch, height=40, font=("Roboto Medium", 16))
        self.btn_launch.grid(row=2, column=0, padx=40, pady=(10, 20), sticky="ew")

        # Footer
        self.lbl_footer = ctk.CTkLabel(self, text="Application will run in background. Use Tray Icon to exit.", font=("Roboto", 10), text_color="gray")
        self.lbl_footer.grid(row=3, column=0, pady=(0, 10))

        # Load the model catalog after the window is drawn.
        self.after(50, self.start_model_load)

    # ------------------------------------------------------------------
    # General tab
    # ------------------------------------------------------------------
    def setup_general_tab(self):
        tab = self.tab_general
        tab.grid_columnconfigure(1, weight=1)

        pad_label = {"padx": 15, "sticky": "w"}

        # OpenCode API key
        ctk.CTkLabel(tab, text="OpenCode API Key:", font=("Roboto", 14)).grid(row=0, column=0, pady=(16, 8), **pad_label)
        self.entry_api_key = ctk.CTkEntry(tab, placeholder_text="sk-...")
        self.entry_api_key.insert(0, self.config.get("opencode_api_key", ""))
        self.entry_api_key.grid(row=0, column=1, padx=(0, 8), pady=(16, 8), sticky="ew")
        self.entry_api_key.bind("<Control-v>", self.on_paste_event)

        self.btn_paste_key = ctk.CTkButton(tab, text="Paste", width=70, command=self.paste_api_key)
        self.btn_paste_key.grid(row=0, column=2, padx=(0, 8), pady=(16, 8))

        self.btn_test_api = ctk.CTkButton(tab, text="Test API", width=90, command=self.test_api)
        self.btn_test_api.grid(row=0, column=3, padx=(0, 15), pady=(16, 8))

        # Preset: model + effort in one click (speed vs accuracy)
        ctk.CTkLabel(tab, text="Preset:", font=("Roboto", 14)).grid(row=1, column=0, pady=8, **pad_label)
        self.combo_preset = ctk.CTkComboBox(
            tab, values=[name for name, _, _ in PRESETS], width=320,
            command=self.on_preset_selected,
        )
        self.combo_preset.set(self._detect_preset())
        self.combo_preset.grid(row=1, column=1, columnspan=3, padx=(0, 15), pady=8, sticky="ew")

        # Model
        ctk.CTkLabel(tab, text="Model:", font=("Roboto", 14)).grid(row=2, column=0, pady=8, **pad_label)
        model_id = self._config_model()
        self.combo_model = ctk.CTkComboBox(tab, values=[model_id], width=320, command=self.on_model_selected)
        self.combo_model.set(model_id)
        self.combo_model.grid(row=2, column=1, columnspan=2, padx=(0, 8), pady=8, sticky="ew")

        self.btn_refresh_models = ctk.CTkButton(tab, text="Refresh List", width=100, command=self.refresh_models)
        self.btn_refresh_models.grid(row=2, column=3, padx=(0, 15), pady=8)

        # Reasoning effort
        ctk.CTkLabel(tab, text="Effort:", font=("Roboto", 14)).grid(row=3, column=0, pady=8, **pad_label)
        initial_effort = str(self.config.get("reasoning_effort", "default") or "default")
        self.combo_effort = ctk.CTkComboBox(tab, values=[initial_effort], width=160, command=self.on_effort_selected)
        self.combo_effort.set(initial_effort)
        self.combo_effort.grid(row=3, column=1, padx=(0, 8), pady=8, sticky="w")

        ctk.CTkLabel(tab, text="Only for models with reasoning support", font=("Roboto", 10), text_color="gray").grid(
            row=3, column=2, columnspan=2, padx=(0, 15), pady=8, sticky="w"
        )

        # Accuracy model (used by the retry hotkey)
        ctk.CTkLabel(tab, text="Accuracy Model:", font=("Roboto", 14)).grid(row=4, column=0, pady=8, **pad_label)
        accuracy_id = self._config_accuracy_model()
        self.combo_accuracy = ctk.CTkComboBox(tab, values=[accuracy_id], width=320)
        self.combo_accuracy.set(accuracy_id)
        self.combo_accuracy.grid(row=4, column=1, columnspan=2, padx=(0, 8), pady=8, sticky="ew")

        # Hotkeys
        self.entry_trigger, self.btn_record_trigger = self._create_hotkey_row(
            tab, 5, "Trigger Hotkey:", self.config.get("trigger_hotkey", "<ctrl>+<alt>+z"), "<ctrl>+<alt>+z"
        )
        self.entry_reveal, self.btn_record_reveal = self._create_hotkey_row(
            tab, 6, "Reveal Key:", self.config.get("reveal_hotkey", "<alt>"), "<alt>"
        )
        self.entry_cycle, self.btn_record_cycle = self._create_hotkey_row(
            tab, 7, "Cycle Model Key:", self.config.get("cycle_model_hotkey", "<ctrl>+<alt>+m"), "<ctrl>+<alt>+m"
        )
        self.entry_retry, self.btn_record_retry = self._create_hotkey_row(
            tab, 8, "Retry Key:", self.config.get("retry_hotkey", "<ctrl>+<alt>+r"), "<ctrl>+<alt>+r"
        )

    def _create_hotkey_row(self, parent, row, label_text, value, placeholder):
        """Create a label + entry + Record button row and return the widgets."""
        ctk.CTkLabel(parent, text=label_text, font=("Roboto", 14)).grid(row=row, column=0, padx=15, pady=6, sticky="w")
        entry = ctk.CTkEntry(parent, placeholder_text=placeholder, width=150)
        entry.insert(0, value)
        entry.grid(row=row, column=1, padx=(0, 8), pady=6, sticky="ew")

        btn = ctk.CTkButton(parent, text="Record", width=80)
        btn.configure(command=lambda: self.start_recording(entry, btn))
        btn.grid(row=row, column=2, padx=(0, 15), pady=6, sticky="w")
        return entry, btn

    def _config_model(self):
        return str(self.config.get("model") or DEFAULT_MODEL)

    def _config_accuracy_model(self):
        return str(self.config.get("accuracy_model") or DEFAULT_ACCURACY_MODEL)

    # ------------------------------------------------------------------
    # Presets (model + effort in one click)
    # ------------------------------------------------------------------
    def _detect_preset(self):
        """Show the preset matching the saved model/effort, otherwise Custom."""
        model = self._config_model()
        effort = str(self.config.get("reasoning_effort") or "").strip().lower()
        for name, preset_model, preset_effort in PRESETS:
            if preset_model and preset_model == model and preset_effort == effort:
                return name
        return PRESETS[-1][0]

    def on_preset_selected(self, label):
        logger.info("Выбран пресет: %s", label)
        for name, preset_model, preset_effort in PRESETS:
            if name != label or not preset_model:
                continue
            self._apply_model_choice(preset_model)
            self._refresh_effort_values(preset_model)
            values = list(self.combo_effort.cget("values") or [])
            if preset_effort in values:
                self.combo_effort.set(preset_effort)
            else:
                self.combo_effort.set("default")
            return

    def _apply_model_choice(self, model_id):
        """Select a model in the combobox by id, adding it if the catalog lacks it."""
        if model_id not in self.model_id_to_label:
            self.model_id_to_label[model_id] = model_id
            self.model_label_to_id[model_id] = model_id
            values = list(self.combo_model.cget("values") or [])
            if model_id not in values:
                values.append(model_id)
                self.combo_model.configure(values=values)
        self.combo_model.set(self.model_id_to_label[model_id])

    def on_effort_selected(self, _value=None):
        """Manual effort change means the model+effort combo is no longer a preset."""
        if hasattr(self, "combo_preset"):
            self.combo_preset.set(PRESETS[-1][0])

    def paste_api_key(self):
        try:
            clipboard_text = self.clipboard_get()
        except tk.TclError:
            return
        self.entry_api_key.delete(0, tk.END)
        self.entry_api_key.insert(0, clipboard_text.strip())

    def on_paste_event(self, event):
        self.paste_api_key()
        return "break"

    def test_api(self):
        """Test the OpenCode API with the current key and model."""
        api_key = self.entry_api_key.get().strip()
        if not api_key:
            messagebox.showerror("API Test", "Please enter an OpenCode API key first.")
            return

        # Read Tk widgets here, in the main thread, before starting the worker.
        model_id = self._resolve_model_id(self.combo_model.get()) or None

        self.config["opencode_api_key"] = api_key
        try:
            save_config(self.config)
        except Exception as exc:
            messagebox.showerror("API Test", f"Could not save the API key: {exc}")
            return

        self.btn_test_api.configure(state="disabled", text="Testing...")
        logger.info("Test API: model=%s", model_id)
        threading.Thread(target=self._test_api_worker, args=(model_id,), daemon=True).start()

    def _test_api_worker(self, model_id):
        try:
            import ai_client

            ok, message = ai_client.test_api(model_id)
        except Exception as exc:
            ok, message = False, f"API test failed: {exc}"
        self._ui_call(lambda: self._finish_api_test(bool(ok), str(message)))

    def _finish_api_test(self, ok, message):
        logger.info("Test API результат: ok=%s | %s", ok, message)
        self.btn_test_api.configure(state="normal", text="Test API")
        if ok:
            messagebox.showinfo("API Test", message)
        else:
            messagebox.showerror("API Test", message)

    # ------------------------------------------------------------------
    # Model catalog
    # ------------------------------------------------------------------
    def start_model_load(self, force=False):
        """Load the vision model catalog in a background thread."""
        self.btn_refresh_models.configure(state="disabled", text="Loading...")
        threading.Thread(target=self._load_models_worker, args=(bool(force),), daemon=True).start()

    def refresh_models(self):
        self.start_model_load(force=True)

    def _load_models_worker(self, force):
        items = []
        error = None
        try:
            import models

            if force:
                try:
                    models.get_models(force_refresh=True)
                except Exception as exc:
                    logger.warning("Model refresh failed, using cache: %s", exc)
            items = list(models.get_vision_models())
        except Exception as exc:
            error = str(exc) or exc.__class__.__name__
        self._ui_call(lambda: self._apply_models(items, error))

    def _apply_models(self, items, error=None):
        self.btn_refresh_models.configure(state="normal", text="Refresh List")
        if error:
            logger.warning("Could not load model catalog: %s", error)

        # Flash models first, then alphabetical order.
        items = sorted(items, key=lambda info: (0 if "flash" in info.id.lower() else 1, info.id.lower()))

        self.model_infos = {info.id: info for info in items}
        self.model_label_to_id = {}
        self.model_id_to_label = {}
        labels = []
        for info in items:
            label = self._format_model_label(info)
            if label in self.model_label_to_id:
                continue
            self.model_label_to_id[label] = info.id
            self.model_id_to_label[info.id] = label
            labels.append(label)

        current_model = self._resolve_model_id(self.combo_model.get()) or self._config_model()
        current_accuracy = self._resolve_model_id(self.combo_accuracy.get()) or self._config_accuracy_model()

        self._fill_model_combo(self.combo_model, labels, current_model)
        self._fill_model_combo(self.combo_accuracy, labels, current_accuracy)
        self._refresh_effort_values(current_model)

    def _format_model_label(self, info):
        limit = f"${info.monthly_limit_usd}/mo" if info.monthly_limit_usd is not None else "$?"
        badges = " · [vision]" if info.supports_images else ""
        return f"{info.id} · {info.api} · {limit}{badges}"

    def _fill_model_combo(self, combo, labels, model_id):
        values = list(labels)
        if model_id and model_id not in self.model_id_to_label:
            # Keep the saved model visible even if it is missing from the catalog.
            fallback = model_id
            self.model_label_to_id[fallback] = model_id
            self.model_id_to_label[model_id] = fallback
            values.insert(0, fallback)
        if not values:
            values = [model_id or DEFAULT_MODEL]
        combo.configure(values=values)
        combo.set(self.model_id_to_label.get(model_id, model_id))

    def _resolve_model_id(self, label):
        """Return a model id from a display label, without parsing when possible."""
        label = (label or "").strip()
        if not label:
            return ""
        if label in self.model_label_to_id:
            return self.model_label_to_id[label]
        return label.split(" · ", 1)[0].strip()

    def on_model_selected(self, value):
        self._refresh_effort_values(self._resolve_model_id(value))
        if hasattr(self, "combo_preset"):
            self.combo_preset.set(PRESETS[-1][0])

    def _refresh_effort_values(self, model_id=None):
        """Update the effort combobox for the selected model."""
        if model_id is None:
            model_id = self._resolve_model_id(self.combo_model.get())

        info = self.model_infos.get(model_id)
        if info is None:
            # Catalog unavailable: keep the field usable with common values.
            current = str(self.config.get("reasoning_effort", "default") or "default")
            values = ["default", "none", "low", "medium", "high"]
            if current not in values:
                values.insert(0, current)
            self.combo_effort.configure(values=values, state="normal")
            self.combo_effort.set(current)
            return

        current = self.combo_effort.get().strip() or "default"
        if info.supports_effort and info.efforts:
            values = ["default"] + [effort for effort in info.efforts if effort != "default"]
            if current not in values:
                current = "default"
            self.combo_effort.configure(values=values, state="normal")
            self.combo_effort.set(current)
        else:
            self.combo_effort.configure(values=["default"])
            self.combo_effort.set("default")
            self.combo_effort.configure(state="disabled")

    # ------------------------------------------------------------------
    # Overlay tab
    # ------------------------------------------------------------------
    def setup_overlay_tab(self):
        tab = self.tab_overlay
        tab.grid_columnconfigure(1, weight=1)

        # Position
        ctk.CTkLabel(tab, text="Position:").grid(row=0, column=0, padx=10, pady=10, sticky="w")
        self.combo_position = ctk.CTkComboBox(tab, values=["Top-Right", "Top-Left", "Bottom-Right", "Bottom-Left"])
        self.combo_position.set(self.config.get("overlay_position", "Top-Right"))
        self.combo_position.grid(row=0, column=1, padx=10, pady=10, sticky="ew")

        # Offsets
        ctk.CTkLabel(tab, text="Offset X:").grid(row=1, column=0, padx=10, pady=5, sticky="w")
        self.entry_offset_x = ctk.CTkEntry(tab)
        self.entry_offset_x.insert(0, str(self.config.get("overlay_offset_x", 50)))
        self.entry_offset_x.grid(row=1, column=1, padx=10, pady=5, sticky="ew")

        ctk.CTkLabel(tab, text="Offset Y:").grid(row=2, column=0, padx=10, pady=5, sticky="w")
        self.entry_offset_y = ctk.CTkEntry(tab)
        self.entry_offset_y.insert(0, str(self.config.get("overlay_offset_y", 20)))
        self.entry_offset_y.grid(row=2, column=1, padx=10, pady=5, sticky="ew")

        # Opacity
        ctk.CTkLabel(tab, text="Opacity:").grid(row=3, column=0, padx=10, pady=10, sticky="w")
        self.slider_opacity = ctk.CTkSlider(tab, from_=0.1, to=1.0, number_of_steps=9)
        self.slider_opacity.set(self.config.get("overlay_opacity", 0.8))
        self.slider_opacity.grid(row=3, column=1, padx=10, pady=10, sticky="ew")

        # Size
        ctk.CTkLabel(tab, text="Indicator Size:").grid(row=4, column=0, padx=10, pady=5, sticky="w")
        self.slider_size = ctk.CTkSlider(tab, from_=5, to=30, number_of_steps=25)
        self.slider_size.set(self.config.get("overlay_size", 12))
        self.slider_size.grid(row=4, column=1, padx=10, pady=5, sticky="ew")

        # Text color (color picker)
        ctk.CTkLabel(tab, text="Text Color:").grid(row=5, column=0, padx=10, pady=5, sticky="w")

        self.color_frame = ctk.CTkFrame(tab, fg_color="transparent")
        self.color_frame.grid(row=5, column=1, padx=10, pady=5, sticky="ew")

        self.current_color = self.config.get("overlay_text_color", "#00FF00")

        self.lbl_color_preview = ctk.CTkLabel(self.color_frame, text="   ", fg_color=self.current_color, width=30, corner_radius=5)
        self.lbl_color_preview.pack(side="left", padx=5)

        self.btn_pick_color = ctk.CTkButton(self.color_frame, text="Pick Color", width=100, command=self.pick_color)
        self.btn_pick_color.pack(side="left", padx=5)

        # Screenshot width
        ctk.CTkLabel(tab, text="Screenshot Max Width (px):").grid(row=6, column=0, padx=10, pady=5, sticky="w")
        self.entry_max_width = ctk.CTkEntry(tab)
        self.entry_max_width.insert(0, str(self.config.get("max_image_width", 1568)))
        self.entry_max_width.grid(row=6, column=1, padx=10, pady=5, sticky="ew")

        # Preview button
        self.btn_preview = ctk.CTkButton(tab, text="Show Preview", command=self.toggle_preview, fg_color="gray")
        self.btn_preview.grid(row=7, column=0, columnspan=2, padx=10, pady=20)

    def pick_color(self):
        color = colorchooser.askcolor(initialcolor=self.current_color)
        if color[1]:  # color is ((r, g, b), hex)
            self.current_color = color[1]
            self.lbl_color_preview.configure(fg_color=self.current_color)

    # ------------------------------------------------------------------
    # Preview and hotkey recording
    # ------------------------------------------------------------------
    def toggle_preview(self):
        if self.preview_process and self.preview_process.poll() is None:
            self._terminate_preview()
            self.btn_preview.configure(text="Show Preview", fg_color="gray")
            return

        if not self.save_current_config():
            return

        try:
            if getattr(sys, "frozen", False):
                self.preview_process = subprocess.Popen([sys.executable, "--preview"], cwd=os.path.dirname(sys.executable))
            else:
                overlay_script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "overlay.py")
                self.preview_process = subprocess.Popen(
                    [self._python_executable(), overlay_script], cwd=os.path.dirname(overlay_script)
                )
        except Exception as exc:
            self.preview_process = None
            messagebox.showerror("Preview failed", str(exc))
            return

        self.btn_preview.configure(text="Close Preview", fg_color="#3B8ED0")

    def _terminate_preview(self):
        proc = self.preview_process
        self.preview_process = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except Exception:
                logger.debug("Could not terminate preview process", exc_info=True)

    def start_recording(self, entry_widget, btn_widget):
        if self.recording_active:
            return

        self._stop_listener()
        self.recording_active = True
        self.record_session += 1
        session = self.record_session
        self.current_keys = set()

        previous_value = entry_widget.get()
        entry_widget.delete(0, tk.END)
        entry_widget.insert(0, "Press keys...")
        btn_widget.configure(text="Stop", state="disabled")
        self.focus()

        self.listener = keyboard.Listener(
            on_press=lambda key: self.on_key_press(key, entry_widget, session),
            on_release=lambda key: self.on_key_release(key, btn_widget, session),
        )
        try:
            self.listener.start()
        except Exception as exc:
            self.listener = None
            self.recording_active = False
            self.update_entry(entry_widget, previous_value)
            btn_widget.configure(text="Record", state="normal")
            messagebox.showerror("Hotkey Recording", str(exc))

    def format_key(self, key):
        if hasattr(key, "char") and key.char:
            return key.char.lower()
        name = str(key).replace("Key.", "")
        if "_l" in name or "_r" in name:
            name = name.rsplit("_", 1)[0]
        return f"<{name}>"

    def get_hotkey_string(self):
        keys = list(self.current_keys)
        keys.sort(key=lambda k: (0 if "ctrl" in k else 1 if "alt" in k else 2 if "shift" in k else 3 if "cmd" in k else 4))
        return "+".join(keys)

    def on_key_press(self, key, entry_widget, session):
        if not self.recording_active or session != self.record_session:
            return
        key_str = self.format_key(key)
        if not key_str:
            return
        self.current_keys.add(key_str)
        hotkey_str = self.get_hotkey_string()
        self._ui_call(lambda: self._update_recorded_entry(entry_widget, hotkey_str, session))

    def on_key_release(self, key, btn_widget, session):
        if not self.recording_active or session != self.record_session or not self.current_keys:
            return
        self._ui_call(lambda: self._finish_recording(btn_widget, session))

    def _update_recorded_entry(self, entry_widget, text, session):
        # Runs in the main thread only.
        if session != self.record_session:
            return
        self.update_entry(entry_widget, text)

    def _finish_recording(self, btn_widget, session):
        # Runs in the main thread only.
        if not self.recording_active or session != self.record_session:
            return
        self._stop_listener()
        btn_widget.configure(text="Record", state="normal")

    def update_entry(self, entry, text):
        entry.delete(0, tk.END)
        entry.insert(0, text)

    def _stop_listener(self):
        listener = self.listener
        self.listener = None
        self.recording_active = False
        if listener is not None:
            try:
                listener.stop()
            except Exception:
                logger.debug("Could not stop hotkey listener", exc_info=True)

    # ------------------------------------------------------------------
    # Config
    # ------------------------------------------------------------------
    def save_current_config(self):
        """Validate widgets and persist all launcher settings."""
        try:
            trigger = self.entry_trigger.get().strip()
            reveal = self.entry_reveal.get().strip()
            cycle_model = self.entry_cycle.get().strip()
            retry = self.entry_retry.get().strip()

            hotkeys = {
                "Trigger hotkey": trigger,
                "Reveal key": reveal,
                "Cycle model key": cycle_model,
                "Retry key": retry,
            }
            for name, value in hotkeys.items():
                if not value or value == "Press keys...":
                    raise ValueError(f"{name} cannot be empty.")

            if self._is_modifier_only(trigger):
                raise ValueError("Trigger hotkey must include a regular key, not only modifiers.")

            model_id = self._resolve_model_id(self.combo_model.get())
            accuracy_model_id = self._resolve_model_id(self.combo_accuracy.get())
            if not model_id:
                raise ValueError("Model cannot be empty.")
            if not accuracy_model_id:
                raise ValueError("Accuracy model cannot be empty.")

            offset_x = self._parse_int(self.entry_offset_x, "Offset X")
            offset_y = self._parse_int(self.entry_offset_y, "Offset Y")
            max_width = self._parse_int(self.entry_max_width, "Screenshot max width", 800, 3000)
            opacity = round(float(self.slider_opacity.get()), 2)
            indicator_size = int(self.slider_size.get())
        except ValueError as exc:
            messagebox.showerror("Invalid value", str(exc))
            return False

        info = self.model_infos.get(model_id)
        if info is not None and not (info.supports_effort and info.efforts):
            effort = ""
        else:
            # "default" means "let the provider decide", stored as an empty value.
            effort = self.combo_effort.get().strip()
            if effort == "default":
                effort = ""

        # Keep keys owned by other modules, adding schema defaults when missing.
        self.config.setdefault("provider", "opencode")
        self.config.setdefault("gemini_api_key", "")
        self.config.setdefault("overlay_font_size", 12)
        self.config.setdefault("history_file", "history.jsonl")
        self.config.setdefault("log_level", "INFO")

        self.config.update(
            {
                "opencode_api_key": self.entry_api_key.get().strip(),
                "model": model_id,
                "accuracy_model": accuracy_model_id,
                "reasoning_effort": effort,
                "trigger_hotkey": trigger,
                "reveal_hotkey": reveal,
                "cycle_model_hotkey": cycle_model,
                "retry_hotkey": retry,
                "overlay_position": self.combo_position.get(),
                "overlay_offset_x": offset_x,
                "overlay_offset_y": offset_y,
                "overlay_opacity": opacity,
                "overlay_size": indicator_size,
                "overlay_text_color": self.current_color,
                "max_image_width": max_width,
            }
        )

        favorites = self.config.get("favorite_models")
        if not isinstance(favorites, list) or not favorites:
            self.config["favorite_models"] = [model_id]

        try:
            save_config(self.config)
        except Exception as exc:
            logger.exception("Не удалось сохранить конфиг")
            messagebox.showerror("Error", f"Could not save config: {exc}")
            return False
        logger.info(
            "Конфиг сохранён: model=%s effort=%r accuracy=%s trigger=%s",
            model_id, effort, accuracy_model_id, trigger,
        )
        return True

    def _parse_int(self, widget, name, minimum=None, maximum=None):
        raw = widget.get().strip()
        try:
            value = int(raw)
        except (TypeError, ValueError):
            raise ValueError(f"{name} must be an integer (got '{raw}').")
        if minimum is not None and value < minimum:
            raise ValueError(f"{name} must be at least {minimum}.")
        if maximum is not None and value > maximum:
            raise ValueError(f"{name} must be at most {maximum}.")
        return value

    @staticmethod
    def _is_modifier_only(hotkey):
        parts = [part.strip() for part in hotkey.split("+") if part.strip()]
        return bool(parts) and all(part in MODIFIER_KEYS for part in parts)

    # ------------------------------------------------------------------
    # Launch / exit
    # ------------------------------------------------------------------
    def on_launch(self):
        if not self.save_current_config():
            return

        self._terminate_preview()
        self._stop_listener()

        try:
            if getattr(sys, "frozen", False):
                command = [sys.executable, "--worker"]
                workdir = os.path.dirname(sys.executable)
            else:
                main_script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "main.py")
                command = [self._python_executable(), main_script]
                workdir = os.path.dirname(main_script)
            logger.info("Launch worker: %s (cwd=%s)", command, workdir)
            subprocess.Popen(command, cwd=workdir)
        except Exception as exc:
            logger.exception("Не удалось запустить worker")
            messagebox.showerror("Launch failed", str(exc))
            return

        self.destroy()

    def _python_executable(self):
        """Prefer pythonw.exe on Windows so no console window appears."""
        if sys.platform == "win32":
            pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
            if os.path.exists(pythonw):
                return pythonw
        return sys.executable

    def on_close(self):
        logger.info("Лаунчер закрыт пользователем")
        self._terminate_preview()
        self._stop_listener()
        self.destroy()

    def bring_to_front(self):
        """Поднять уже открытое окно (вторая копия просит показать его)."""
        try:
            self.deiconify()
            self.lift()
            self.attributes("-topmost", True)
            self.after(250, lambda: self.attributes("-topmost", False))
            self.focus_force()
            logger.info("Лаунчер поднят на передний план")
        except Exception:
            logger.debug("не удалось поднять окно", exc_info=True)

    def _ui_call(self, callback):
        """Schedule a UI update on the main thread."""
        try:
            self.after(0, callback)
        except (RuntimeError, tk.TclError):
            logger.debug("Window closed before UI update", exc_info=True)

    def run(self):
        self.mainloop()


def run_launcher() -> int:
    """Single-instance launcher: a second copy raises the existing window."""
    from single_instance import InstanceGuard, LAUNCHER_PORT

    guard = InstanceGuard(LAUNCHER_PORT, "launcher")
    if not guard.acquire():
        logger.info("Лаунчер уже открыт — прошу показать существующее окно")
        guard.notify("show")
        return 0

    try:
        app = Launcher()
        guard.set_handler(lambda _msg: app._ui_call(app.bring_to_front))
        app.run()
        return 0
    finally:
        guard.release()


if __name__ == "__main__":
    if "--worker" in sys.argv:
        import main

        main.main()
    elif "--preview" in sys.argv:
        import overlay

        overlay.main()
    else:
        raise SystemExit(run_launcher())
