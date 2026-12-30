"""The "Portrait or landscape?" window of Rotate PDF, in the middle of the screen.

Looks like the flyout (flyout.py) and shares its colors, shapes and shadow.
After a choice the same window shows how it goes: a gray check mark while the
pages turn, which becomes green when they are saved, and then the window closes.
A failure shows a red cross and the reason, and stays until it is closed.
"""

import logging
import time
import tkinter as tk
import tkinter.font as tkfont
from ctypes import byref, wintypes

from PIL import Image, ImageDraw, ImageTk

import flyout
import shadow
from pdf_rotate import LANDSCAPE, PORTRAIT

log = logging.getLogger("TFR")

CLOSE = chr(0xE711)     # Segoe Fluent Icons character
CHOICES = (PORTRAIT, LANDSCAPE)

# Rotating often takes a moment too short to see. A state that shows for less
# than about half a second looks like a flicker, so gray stays at least that long.
WORKING_MS = 500
TURN_GREEN_MS = 167     # Windows' "fast" animation length
# Long enough to notice while already looking at the window. (The usual 3 to 5
# seconds are for messages that appear elsewhere and have to be read.)
DONE_MS = 1200

# Windows' own success and error colors, on a dark and on a light background
SUCCESS = {False: "#6CCB5F", True: "#0F7B0F"}
FAILURE = {False: "#FF99A4", True: "#C42B1C"}


def _page_image(size, wanted, color, line):
    """An outlined page, standing or lying, on a transparent background."""
    k = flyout.SUPERSAMPLE
    image = Image.new("RGBA", (size * k, size * k), (0, 0, 0, 0))
    long, short = size * k * 0.92, size * k * 0.66
    w, h = (short, long) if wanted == PORTRAIT else (long, short)
    x, y = (size * k - w) / 2, (size * k - h) / 2
    ImageDraw.Draw(image).rounded_rectangle(
        (x, y, x + w - 1, y + h - 1), size * k * 0.08, outline=color, width=line * k)
    return image.resize((size, size), Image.LANCZOS)


def _badge_image(size, color, mark, ok):
    """A filled circle with a check mark, or with a cross when not ok."""
    k = flyout.SUPERSAMPLE
    s = size * k
    image = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.ellipse((0, 0, s - 1, s - 1), fill=color)
    width = round(s * 0.07)
    lines = ([(0.29, 0.52), (0.44, 0.66), (0.72, 0.36)],) if ok else (
        [(0.34, 0.34), (0.66, 0.66)], [(0.66, 0.34), (0.34, 0.66)])
    for points in lines:
        points = [(x * s, y * s) for x, y in points]
        draw.line(points, fill=mark, width=width, joint="curve")
        for x, y in points:     # Round ends
            draw.ellipse((x - width / 2, y - width / 2, x + width / 2, y + width / 2), fill=mark)
    return image.resize((size, size), Image.LANCZOS)


class RotateDialog:
    # Sizes in logical pixels (at 100% display scale)
    WIDTH = 300
    SIDE = 16
    TITLE = 24          # Middle of the title
    NAME = 46           # Middle of the file name
    DETAIL = 64         # Middle of the page counts
    BUTTONS = 84        # Top of the two buttons
    BUTTON_HEIGHT = 92
    GAP = 8
    PAGE = 36           # The page drawn in a button
    CLOSE_BOX = 26
    BADGE = 52          # The check mark's circle

    def __init__(self, root, theme, name, detail, suggested, on_choose):
        """name, detail: the two lines under the title. suggested: PORTRAIT or
        LANDSCAPE, what Enter chooses. on_choose(wanted) starts the rotation and
        returns whether it started; its end is reported to finish(). Closing
        the window without a choice calls nothing."""
        self.root, self.on_choose = root, on_choose
        self.theme = theme
        self.state = "asking"       # Then "working", and "done" or "failed"
        self._timer = None
        self.selected = suggested
        self._pressed = ""
        self._shadow = None

        cursor = wintypes.POINT()
        flyout.user32.GetCursorPos(byref(cursor))
        screen, area, dpi = flyout._monitor_info(
            flyout.user32.MonitorFromPoint(cursor, flyout.MONITOR_DEFAULTTONEAREST))
        scale = dpi / 96

        def px(value):
            return round(value * scale)

        self._px = px

        width, side = px(self.WIDTH), px(self.SIDE)
        height = px(self.BUTTONS + self.BUTTON_HEIGHT) + side
        x = (area[0] + area[2] - width) // 2
        y = (area[1] + area[3] - height) // 2

        window = self.window = tk.Toplevel(root)
        window.withdraw()
        window.title("Rotate PDF")
        window.overrideredirect(True)
        window.attributes("-topmost", True)
        canvas = self.canvas = tk.Canvas(
            window, width=width, height=height, bg=theme.background,
            highlightthickness=0, borderwidth=0)
        canvas.pack()

        families = set(tkfont.families(root))

        def font(size, *names):
            family = next((f for f in names if f in families), "Segoe UI")
            return tkfont.Font(root, family=family, size=-px(size))

        title = font(14, "Segoe UI Variable Text Semibold", "Segoe UI Semibold")
        label = font(12, "Segoe UI Variable Text")
        small = font(11, "Segoe UI Variable Text")
        icon = font(10, "Segoe Fluent Icons", "Segoe MDL2 Assets")
        file = font(12, "Segoe UI")     # The Variable family has no Hebrew letters
        self._fonts = title, label, small, icon, file     # tkinter drops fonts nothing refers to

        canvas.create_text(side, px(self.TITLE), anchor="w", text="Rotate PDF",
                           font=title, fill=theme.text)
        canvas.create_text(side, px(self.NAME), anchor="w", font=file, fill=theme.text,
                           text=self._shorten(name, file, width - 2 * side))
        self._detail = canvas.create_text(side, px(self.DETAIL), anchor="w", text=detail,
                           font=small, fill=theme.secondary)

        # ----- Close button -----
        box = px(self.CLOSE_BOX)
        left, top = width - side - box + px(8), px(self.TITLE) - box // 2
        self._close_images = [self._photo(flyout.rounded_rect_image(
            box, box, px(4), color, theme.background)) for color in (theme.hover, theme.pressed)]
        self._close_item = canvas.create_image(left, top, anchor="nw", state="hidden")
        canvas.create_text(left + box // 2, top + box // 2, text=CLOSE, font=icon,
                           fill=theme.secondary)
        self._boxes = {None: (left, top, left + box, top + box)}

        # ----- Portrait and landscape -----
        line = max(1, px(1))
        w, h = (width - 2 * side - px(self.GAP)) // 2, px(self.BUTTON_HEIGHT)
        self._button_images = {     # (selected, pressed)
            (chosen, down): self._photo(flyout.rounded_rect_image(
                w, h, px(6), theme.pressed if down else theme.hover, theme.background,
                theme.accent if chosen else theme.border, 2 * line if chosen else line))
            for chosen in (False, True) for down in (False, True)}
        self._items = {}
        for index, wanted in enumerate(CHOICES):
            left, top = side + index * (w + px(self.GAP)), px(self.BUTTONS)
            self._items[wanted] = canvas.create_image(left, top, anchor="nw", tags="choice")
            canvas.create_image(left + w // 2, top + px(38), tags="choice", image=self._photo(
                _page_image(px(self.PAGE), wanted, theme.text, max(1, px(1.5)))))
            canvas.create_text(left + w // 2, top + px(74), text=wanted.capitalize(),
                               font=label, fill=theme.text, tags="choice")
            self._boxes[wanted] = (left, top, left + w, top + h)
        self._draw()

        canvas.bind("<Motion>", self._on_motion)
        canvas.bind("<Leave>", lambda e: canvas.itemconfigure(self._close_item, state="hidden"))
        canvas.bind("<ButtonPress-1>", self._on_press)
        canvas.bind("<ButtonRelease-1>", self._on_release)
        window.bind("<Escape>", lambda e: self.close())
        for key in ("Left", "Right", "Tab", "Shift-Tab"):
            window.bind(f"<{key}>", self._switch)
        for key in ("Return", "space"):
            window.bind(f"<{key}>", self._accept)

        window.geometry(f"{width}x{height}+{x}+{y}")
        window.update_idletasks()
        hwnd = self.hwnd = int(window.wm_frame(), 16)
        shadow.cut_corners(hwnd, width, height, scale)
        window.deiconify()
        flyout.user32.SetForegroundWindow(hwnd)
        canvas.focus_force()
        self._shadow = shadow.Shadow()
        self._shadow.draw((x, y, width, height), scale, theme.background, theme.border,
                          theme.shadow)
        self._shadow.show(screen, hwnd)

    @property
    def is_open(self):
        return self.window is not None

    def close(self):
        window, self.window = self.window, None
        if window is None:
            return
        if self._timer is not None:
            self.root.after_cancel(self._timer)
            self._timer = None
        if self._shadow is not None:
            self._shadow.close()
        window.destroy()

    # ---------- After the choice ----------

    def _work(self, wanted):
        """Replace the two buttons with a gray check mark."""
        self.state = "working"
        self._started = time.monotonic()
        canvas = self.canvas
        canvas.delete("choice")
        self._items = {}
        self._boxes = {None: self._boxes[None]}     # Only the close button is left
        canvas.itemconfigure(self._detail, text=f"Turning to {wanted}…")
        self._badge = canvas.create_image(
            self._px(self.WIDTH) // 2, self._px(self.BUTTONS + self.BUTTON_HEIGHT / 2))
        self._show_badge(self.theme.disabled)

    def _show_badge(self, color, ok=True):
        self._badge_photo = ImageTk.PhotoImage(_badge_image(
            self._px(self.BADGE), color, self.theme.background, ok), master=self.window)
        self.canvas.itemconfigure(self._badge, image=self._badge_photo)

    def finish(self, ok, text):
        """Show how the rotation ended. Call on the UI thread, while it is open."""
        gray_left = WORKING_MS - round((time.monotonic() - self._started) * 1000)
        self._timer = self.root.after(max(0, gray_left), lambda: self._end(ok, text))

    def _end(self, ok, text):
        self._timer = None
        light = self.theme.background == flyout.LIGHT.background
        self.state = "done" if ok else "failed"
        if ok:
            self.canvas.itemconfigure(self._detail, text=text)
            self._turn(SUCCESS[light], time.monotonic())
            return
        # The reason can take a few lines, under the cross
        middle = self._px(self.WIDTH) // 2
        self.canvas.itemconfigure(self._detail, text="")
        self.canvas.coords(self._badge, middle, self._px(self.BUTTONS + 4))
        self._show_badge(FAILURE[light], ok=False)
        self.canvas.create_text(
            middle, self._px(self.BUTTONS + 40), anchor="n", text=text, justify="center",
            width=self._px(self.WIDTH - 2 * self.SIDE), font=self._fonts[-1],
            fill=self.theme.text)

    def _turn(self, green, start):
        """Gray to green, then close."""
        t = min(1.0, (time.monotonic() - start) * 1000 / TURN_GREEN_MS)
        if not shadow.animations_enabled():
            t = 1.0
        self._show_badge(flyout._mix(self.theme.disabled, green, t))
        if t < 1:
            self._timer = self.root.after(15, lambda: self._turn(green, start))
        else:
            self._timer = self.root.after(DONE_MS, self.close)

    @staticmethod
    def _shorten(text, font, width):
        """Cut the middle out of a long name, so its end stays visible."""
        if font.measure(text) <= width:
            return text
        keep = len(text)
        while keep > 2:
            keep -= 1
            short = text[:(keep + 1) // 2] + "…" + text[-(keep // 2):]
            if font.measure(short) <= width:
                return short
        return "…"

    def _photo(self, image):
        photo = ImageTk.PhotoImage(image, master=self.window)
        self._images = [*getattr(self, "_images", ()), photo]   # Keep a reference
        return photo

    def _draw(self):
        for wanted, item in self._items.items():
            state = wanted == self.selected, wanted == self._pressed
            self.canvas.itemconfigure(item, image=self._button_images[state])

    def _at(self, x, y):
        """PORTRAIT, LANDSCAPE, None for the close button, or "" for nothing."""
        for name, (x0, y0, x1, y1) in self._boxes.items():
            if x0 <= x < x1 and y0 <= y < y1:
                return name
        return ""

    def _accept(self, _event):
        if self.state == "asking":
            self._choose(self.selected)
        elif self.state != "working":
            self.close()

    def _switch(self, _event):
        if self.state != "asking":
            return "break"
        self.selected = CHOICES[1 - CHOICES.index(self.selected)]
        self._draw()
        return "break"

    def _on_motion(self, event):
        target = self._at(event.x, event.y)
        self.canvas.itemconfigure(self._close_item, image=self._close_images[0],
                                  state="normal" if target is None else "hidden")
        if target and target != self.selected:
            self.selected = target
            self._draw()

    def _on_press(self, event):
        self._pressed = self._at(event.x, event.y)
        if self._pressed is None:
            self.canvas.itemconfigure(self._close_item, image=self._close_images[1])
        self._draw()

    def _on_release(self, event):
        if self.state in ("done", "failed"):
            self.close()    # A click anywhere
            return
        pressed, self._pressed = self._pressed, ""
        if pressed != "" and self._at(event.x, event.y) == pressed:
            if pressed is None:
                self.close()
            else:
                self._choose(pressed)
        else:
            self._draw()

    def _choose(self, wanted):
        if self.on_choose(wanted):
            self._work(wanted)
        else:
            self._draw()
