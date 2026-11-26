"""Emulador ligero de pantalla terminal VT100/ANSI 2D en Python puro."""

from __future__ import annotations

import unicodedata


class TerminalScreen:
    """Mantiene una grilla 2D de caracteres y procesa secuencias ANSI/VT100.

    Diseñado para capturar interfaces TUI basadas en Ink/Bubbletea/tcell sin
    romper palabras durante redibujados parciales (las secuencias de movimiento
    solo reposicionan el cursor y no sobrescriben celdas existentes).
    """

    def __init__(self, cols: int = 150, rows: int = 55) -> None:
        self.cols = max(20, cols)
        self.rows = max(10, rows)

        self._main_grid = self._new_grid()
        self._alt_grid = self._new_grid()
        self._in_alt = False
        self._grid = self._main_grid

        self.row = 0
        self.col = 0
        self._saved_main = (0, 0)
        self._saved_alt = (0, 0)
        self.scroll_top = 0
        self.scroll_bottom = self.rows - 1

        # Estado incremental para secuencias divididas entre lecturas PTY
        self._state = "NORMAL"  # NORMAL, ESC, CSI, OSC, OSC_ESC, STR, STR_ESC, ESC2
        self._buf = ""

    def _new_grid(self) -> list[list[str]]:
        return [[" "] * self.cols for _ in range(self.rows)]

    def cursor_pos(self) -> tuple[int, int]:
        """Devuelve la posición del cursor en base 1 (fila, columna)."""
        return (self.row + 1, self.col + 1)

    def _clamp_cursor(self) -> None:
        self.row = max(0, min(self.rows - 1, self.row))
        self.col = max(0, min(self.cols - 1, self.col))

    def _switch_alt(self, enable: bool, clear_alt: bool = False) -> None:
        if enable and not self._in_alt:
            self._saved_main = (self.row, self.col)
            if clear_alt:
                self._alt_grid = self._new_grid()
            self._in_alt = True
            self._grid = self._alt_grid
            self.row = 0
            self.col = 0
        elif not enable and self._in_alt:
            self._in_alt = False
            self._grid = self._main_grid
            self.row, self.col = self._saved_main
            self._clamp_cursor()

    def _scroll_up(self, count: int = 1) -> None:
        top = self.scroll_top
        bot = self.scroll_bottom
        if top >= bot:
            return
        for _ in range(max(1, count)):
            del self._grid[top]
            self._grid.insert(bot, [" "] * self.cols)

    def _scroll_down(self, count: int = 1) -> None:
        top = self.scroll_top
        bot = self.scroll_bottom
        if top >= bot:
            return
        for _ in range(max(1, count)):
            del self._grid[bot]
            self._grid.insert(top, [" "] * self.cols)

    def _linefeed(self) -> None:
        if self.row == self.scroll_bottom:
            self._scroll_up(1)
        elif self.row < self.rows - 1:
            self.row += 1

    def _reverse_index(self) -> None:
        if self.row == self.scroll_top:
            self._scroll_down(1)
        elif self.row > 0:
            self.row -= 1

    def _move_up(self, n: int) -> None:
        # Los márgenes solo limitan el movimiento si el cursor está dentro de la región
        floor = self.scroll_top if self.row >= self.scroll_top else 0
        self.row = max(floor, self.row - n)

    def _move_down(self, n: int) -> None:
        ceil = self.scroll_bottom if self.row <= self.scroll_bottom else self.rows - 1
        self.row = min(ceil, self.row + n)

    @staticmethod
    def _char_width(ch: str) -> int:
        if unicodedata.combining(ch) or unicodedata.category(ch) in ("Mn", "Me", "Cf"):
            return 0
        if unicodedata.east_asian_width(ch) in ("W", "F"):
            return 2
        return 1

    def _put_char(self, ch: str) -> None:
        width = self._char_width(ch)
        if width == 0:
            return

        if self.col >= self.cols:
            self.col = 0
            self._linefeed()

        if width == 2 and self.col == self.cols - 1:
            self._grid[self.row][self.col] = " "
            self.col = 0
            self._linefeed()

        line = self._grid[self.row]
        # Sobrescribir media celda de un carácter ancho invalida la otra mitad
        if line[self.col] == "" and self.col > 0:
            line[self.col - 1] = " "
        span = 2 if width == 2 and self.col + 1 < self.cols else 1
        after = self.col + span
        if after < self.cols and line[after] == "":
            line[after] = " "

        line[self.col] = ch
        if span == 2:
            line[self.col + 1] = ""
        self.col += span

    def _parse_params(self, raw: str, defaults: list[int] | None = None) -> list[int]:
        if not raw:
            return list(defaults or [])
        parts = raw.split(";")
        result: list[int] = []
        for idx, part in enumerate(parts):
            if part == "":
                if defaults and idx < len(defaults):
                    result.append(defaults[idx])
                else:
                    result.append(0)
            else:
                try:
                    result.append(int(part))
                except ValueError:
                    result.append(0)
        return result

    def _handle_csi(self, seq: str, final: str) -> None:
        # Prefijos privados DEC / xterm (?, >, =, !)
        if seq.startswith("?"):
            modes = self._parse_params(seq[1:])
            if final in ("h", "l"):
                enable = final == "h"
                for m in modes:
                    if m in (1049, 1047, 47):
                        self._switch_alt(enable, clear_alt=(m == 1049 and enable))
            return

        if seq and seq[0] in (">", "=", "<", "!"):
            return

        # Limpiar sufijos intermedios (ej. espacio antes de 'q' en DECSCUSR)
        param_str = seq.rstrip(" !\"#$%&'()*+,-./")

        if final == "m":
            return  # SGR (colores/estilos): ignorado limpiamente

        if final == "A":  # CUU: Cursor Up
            n = max(1, (self._parse_params(param_str, [1]) or [1])[0])
            self._move_up(n)
        elif final == "B":  # CUD: Cursor Down
            n = max(1, (self._parse_params(param_str, [1]) or [1])[0])
            self._move_down(n)
        elif final == "C":  # CUF: Cursor Forward (no sobrescribe)
            n = max(1, (self._parse_params(param_str, [1]) or [1])[0])
            self.col = min(self.cols - 1, self.col + n)
        elif final == "D":  # CUB: Cursor Backward
            n = max(1, (self._parse_params(param_str, [1]) or [1])[0])
            self.col = max(0, self.col - n)
        elif final == "E":  # CNL: Cursor Next Line
            n = max(1, (self._parse_params(param_str, [1]) or [1])[0])
            self._move_down(n)
            self.col = 0
        elif final == "F":  # CPL: Cursor Previous Line
            n = max(1, (self._parse_params(param_str, [1]) or [1])[0])
            self._move_up(n)
            self.col = 0
        elif final in ("G", "`"):  # CHA / HPA: Cursor Horizontal Absolute
            n = max(1, (self._parse_params(param_str, [1]) or [1])[0])
            self.col = min(self.cols - 1, n - 1)
        elif final in ("H", "f"):  # CUP / HVP: Cursor Position
            params = self._parse_params(param_str, [1, 1])
            r = params[0] if len(params) >= 1 and params[0] > 0 else 1
            c = params[1] if len(params) >= 2 and params[1] > 0 else 1
            self.row = max(0, min(self.rows - 1, r - 1))
            self.col = max(0, min(self.cols - 1, c - 1))
        elif final == "d":  # VPA: Vertical Position Absolute
            n = max(1, (self._parse_params(param_str, [1]) or [1])[0])
            self.row = max(0, min(self.rows - 1, n - 1))
        elif final == "J":  # ED: Erase in Display
            mode = (self._parse_params(param_str, [0]) or [0])[0]
            if mode == 0:
                for c in range(self.col, self.cols):
                    self._grid[self.row][c] = " "
                for r in range(self.row + 1, self.rows):
                    self._grid[r] = [" "] * self.cols
            elif mode == 1:
                for r in range(0, self.row):
                    self._grid[r] = [" "] * self.cols
                for c in range(0, min(self.col + 1, self.cols)):
                    self._grid[self.row][c] = " "
            elif mode in (2, 3):
                for r in range(self.rows):
                    self._grid[r] = [" "] * self.cols
        elif final == "K":  # EL: Erase in Line
            mode = (self._parse_params(param_str, [0]) or [0])[0]
            if mode == 0:
                for c in range(self.col, self.cols):
                    self._grid[self.row][c] = " "
            elif mode == 1:
                for c in range(0, min(self.col + 1, self.cols)):
                    self._grid[self.row][c] = " "
            elif mode == 2:
                self._grid[self.row] = [" "] * self.cols
        elif final == "L":  # IL: Insert Lines
            n = max(1, (self._parse_params(param_str, [1]) or [1])[0])
            if self.scroll_top <= self.row <= self.scroll_bottom:
                for _ in range(n):
                    del self._grid[self.scroll_bottom]
                    self._grid.insert(self.row, [" "] * self.cols)
        elif final == "M":  # DL: Delete Lines
            n = max(1, (self._parse_params(param_str, [1]) or [1])[0])
            if self.scroll_top <= self.row <= self.scroll_bottom:
                for _ in range(n):
                    del self._grid[self.row]
                    self._grid.insert(self.scroll_bottom, [" "] * self.cols)
        elif final == "P":  # DCH: Delete Characters
            n = max(1, (self._parse_params(param_str, [1]) or [1])[0])
            col = min(self.col, self.cols - 1)
            row_buf = self._grid[self.row]
            del row_buf[col : col + n]
            row_buf.extend([" "] * (self.cols - len(row_buf)))
        elif final == "@":  # ICH: Insert Characters
            n = max(1, (self._parse_params(param_str, [1]) or [1])[0])
            col = min(self.col, self.cols - 1)
            row_buf = self._grid[self.row]
            row_buf[:] = (row_buf[:col] + [" "] * n + row_buf[col:])[: self.cols]
        elif final == "X":  # ECH: Erase Characters
            n = max(1, (self._parse_params(param_str, [1]) or [1])[0])
            for c in range(self.col, min(self.cols, self.col + n)):
                self._grid[self.row][c] = " "
        elif final == "S":  # SU: Scroll Up
            n = max(1, (self._parse_params(param_str, [1]) or [1])[0])
            self._scroll_up(n)
        elif final == "T":  # SD: Scroll Down
            n = max(1, (self._parse_params(param_str, [1]) or [1])[0])
            self._scroll_down(n)
        elif final == "r":  # DECSTBM: Set Top and Bottom Margins
            params = self._parse_params(param_str, [1, self.rows])
            top = (params[0] if len(params) >= 1 and params[0] > 0 else 1) - 1
            bot = (params[1] if len(params) >= 2 and params[1] > 0 else self.rows) - 1
            top = max(0, min(self.rows - 1, top))
            bot = max(0, min(self.rows - 1, bot))
            if top < bot:
                self.scroll_top = top
                self.scroll_bottom = bot
            else:
                self.scroll_top = 0
                self.scroll_bottom = self.rows - 1
            self.row = 0
            self.col = 0
        elif final == "s":  # Save cursor
            if self._in_alt:
                self._saved_alt = (self.row, self.col)
            else:
                self._saved_main = (self.row, self.col)
        elif final == "u":  # Restore cursor
            self.row, self.col = self._saved_alt if self._in_alt else self._saved_main
            self._clamp_cursor()

    def feed(self, data: str) -> None:
        """Procesa una cadena de salida de terminal y actualiza la grilla."""
        for ch in data:
            if self._state == "NORMAL":
                if ch == "\x1b":
                    self._state = "ESC"
                    self._buf = ""
                elif ch == "\r":
                    self.col = 0
                elif ch in ("\n", "\x0b", "\x0c"):
                    self._linefeed()
                elif ch == "\b":
                    if self.col > 0:
                        self.col -= 1
                elif ch == "\t":
                    next_tab = ((self.col // 8) + 1) * 8
                    self.col = min(self.cols - 1, next_tab)
                elif ord(ch) < 32 or 0x7F <= ord(ch) <= 0x9F:
                    continue  # BEL, otros C0, DEL y C1: sin efecto visible
                else:
                    self._put_char(ch)

            elif self._state == "ESC":
                if ch == "[":
                    self._state = "CSI"
                    self._buf = ""
                elif ch == "]":
                    self._state = "OSC"
                    self._buf = ""
                elif ch in ("P", "_", "^", "X"):
                    self._state = "STR"
                    self._buf = ""
                elif ch in ("(", ")", "*", "+", "-", ".", "/", "#", "%", " "):
                    self._state = "ESC2"  # consumen un byte adicional
                elif ch == "\x1b":
                    self._buf = ""
                elif ch == "M":
                    self._reverse_index()
                    self._state = "NORMAL"
                elif ch == "D":
                    self._linefeed()
                    self._state = "NORMAL"
                elif ch == "E":
                    self.col = 0
                    self._linefeed()
                    self._state = "NORMAL"
                elif ch == "7":
                    if self._in_alt:
                        self._saved_alt = (self.row, self.col)
                    else:
                        self._saved_main = (self.row, self.col)
                    self._state = "NORMAL"
                elif ch == "8":
                    self.row, self.col = (
                        self._saved_alt if self._in_alt else self._saved_main
                    )
                    self._clamp_cursor()
                    self._state = "NORMAL"
                elif ch == "c":
                    self._main_grid = self._new_grid()
                    self._alt_grid = self._new_grid()
                    self._in_alt = False
                    self._grid = self._main_grid
                    self.row = 0
                    self.col = 0
                    self.scroll_top = 0
                    self.scroll_bottom = self.rows - 1
                    self._state = "NORMAL"
                else:
                    self._state = "NORMAL"

            elif self._state == "ESC2":
                self._state = "NORMAL"

            elif self._state == "CSI":
                if "@" <= ch <= "~":
                    self._handle_csi(self._buf, ch)
                    self._state = "NORMAL"
                    self._buf = ""
                elif ch == "\x1b":
                    self._state = "ESC"
                    self._buf = ""
                elif ch in ("\x18", "\x1a"):  # CAN / SUB abortan la secuencia
                    self._state = "NORMAL"
                    self._buf = ""
                elif ch == "\r":
                    self.col = 0  # controles C0 se ejecutan dentro de un CSI
                elif ch == "\n":
                    self._linefeed()
                elif len(self._buf) < 64:
                    self._buf += ch

            elif self._state == "OSC":
                if ch == "\x07":
                    self._state = "NORMAL"
                elif ch == "\x1b":
                    self._state = "OSC_ESC"

            elif self._state == "OSC_ESC":
                if ch == "\\":
                    self._state = "NORMAL"
                else:
                    self._state = "OSC"

            elif self._state == "STR":
                if ch == "\x07":
                    self._state = "NORMAL"
                elif ch == "\x1b":
                    self._state = "STR_ESC"

            elif self._state == "STR_ESC":
                if ch == "\\":
                    self._state = "NORMAL"
                else:
                    self._state = "STR"

    def lines(self) -> list[str]:
        """Devuelve todas las filas de la pantalla sin espacios finales."""
        rendered = ["".join(row).rstrip() for row in self._grid]
        while rendered and not rendered[-1]:
            rendered.pop()
        return rendered

    def render(self) -> str:
        """Devuelve el contenido visible completo como texto multilínea."""
        return "\n".join(self.lines())
