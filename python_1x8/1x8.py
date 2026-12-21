import struct, threading, queue, time, collections
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
import numpy as np
import pandas as pd
import serial, serial.tools.list_ports
import matplotlib
matplotlib.use("TkAgg")
from matplotlib.figure import Figure
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg

BAUD      = 921600
N         = 8
FS        = 21                    # frame size: AA 55 | seq(2) | t_us(4) | pk(12) | chk
WINDOW_S  = 5.0                   # rolling trace length
MAX_ROWS  = 1_048_575             # Excel sheet limit (minus header)
GUI_MS    = 40                    # GUI refresh period (~25 Hz)


def unpack12(pk):
    v = []
    for i in range(4):
        b0, b1, b2 = pk[3*i], pk[3*i+1], pk[3*i+2]
        v.append(b0 | ((b1 & 0xF) << 8))
        v.append((b1 >> 4) | (b2 << 4))
    return v


class Reader(threading.Thread):
    def __init__(self, port, out_q):
        super().__init__(daemon=True)
        self.port, self.q = port, out_q
        self.stop_evt = threading.Event()
        self.bad_chk = 0
        self.error = None

    def run(self):
        buf = bytearray()
        last_seq = None
        t_prev, t_off = None, 0
        try:
            with serial.Serial(self.port, BAUD, timeout=0.05) as s:
                time.sleep(2.0)                    # DTR auto-reset boot time
                s.reset_input_buffer()
                while not self.stop_evt.is_set():
                    buf += s.read(max(1, s.in_waiting))
                    while len(buf) >= FS:
                        if buf[0] != 0xAA or buf[1] != 0x55:
                            del buf[0]; continue
                        fr = bytes(buf[:FS])
                        x = 0
                        for b in fr[2:20]:
                            x ^= b
                        if x != fr[20]:
                            self.bad_chk += 1
                            del buf[0]; continue
                        del buf[:FS]
                        seq, t_us = struct.unpack_from("<HI", fr, 2)
                        if t_prev is not None and t_us < t_prev:
                            t_off += 1 << 32       # micros() wrap every ~71.6 min
                        t_prev = t_us
                        gap = 0 if last_seq is None else (seq - last_seq - 1) & 0xFFFF
                        last_seq = seq
                        self.q.put((seq, (t_us + t_off) / 1e6, gap, unpack12(fr[8:20])))
        except Exception as e:
            self.error = str(e)


class App:
    def __init__(self, root):
        self.root = root
        root.title("1x8 ADC monitor")
        self.q = queue.Queue()
        self.reader = None
        self.recording = False
        self.rows = []
        self.t0_rec = None
        self.hist = collections.deque(maxlen=int(WINDOW_S * 4000))
        self.frames_total = 0
        self.dropped = 0
        self.fps_t, self.fps_n, self.fps = time.time(), 0, 0.0

        top = ttk.Frame(root); top.pack(fill="x", padx=6, pady=4)
        ttk.Label(top, text="Port:").pack(side="left")
        self.port_var = tk.StringVar()
        self.port_cb = ttk.Combobox(top, textvariable=self.port_var, width=14)
        self.port_cb.pack(side="left", padx=4)
        ttk.Button(top, text="Refresh", command=self.refresh_ports).pack(side="left")
        self.conn_btn = ttk.Button(top, text="Connect", command=self.toggle_conn)
        self.conn_btn.pack(side="left", padx=6)
        self.rec_btn = ttk.Button(top, text="Start Recording", command=self.toggle_rec, state="disabled")
        self.rec_btn.pack(side="left", padx=6)
        self.save_btn = ttk.Button(top, text="Save to Excel", command=self.save, state="disabled")
        self.save_btn.pack(side="left", padx=6)
        ttk.Button(top, text="Clear Recording", command=self.clear).pack(side="left")

        self.status = tk.StringVar(value="Disconnected")
        ttk.Label(root, textvariable=self.status).pack(anchor="w", padx=8)

        self.fig = Figure(figsize=(9, 6), tight_layout=True)
        self.ax_bar = self.fig.add_subplot(211)
        self.bars = self.ax_bar.bar(range(N), [0]*N, color="tab:blue")
        self.ax_bar.set_ylim(0, 4095); self.ax_bar.set_xticks(range(N))
        self.ax_bar.set_xlabel("Channel"); self.ax_bar.set_ylabel("ADC counts")
        self.labels = [self.ax_bar.text(i, 0, "", ha="center", va="bottom", fontsize=8) for i in range(N)]
        self.ax_ln = self.fig.add_subplot(212)
        self.lines = [self.ax_ln.plot([], [], lw=1, label=f"ch{i}")[0] for i in range(N)]
        self.ax_ln.set_ylim(0, 4095); self.ax_ln.set_xlabel("Time (s)")
        self.ax_ln.set_ylabel("ADC counts"); self.ax_ln.legend(ncol=8, fontsize=7, loc="upper right")
        self.canvas = FigureCanvasTkAgg(self.fig, root)
        self.canvas.get_tk_widget().pack(fill="both", expand=True)

        self.refresh_ports()
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.tick()

    def refresh_ports(self):
        ports = [p.device for p in serial.tools.list_ports.comports()]
        self.port_cb["values"] = ports
        if ports and not self.port_var.get():
            self.port_var.set(ports[0])

    def toggle_conn(self):
        if self.reader:
            self.disconnect()
        else:
            port = self.port_var.get()
            if not port:
                messagebox.showerror("Port", "Select a serial port"); return
            self.q = queue.Queue()
            self.hist.clear(); self.frames_total = 0; self.dropped = 0
            self.reader = Reader(port, self.q); self.reader.start()
            self.conn_btn.config(text="Disconnect")
            self.rec_btn.config(state="normal")

    def disconnect(self):
        if self.recording:
            self.toggle_rec()
        if self.reader:
            self.reader.stop_evt.set(); self.reader = None
        self.conn_btn.config(text="Connect")
        self.rec_btn.config(state="disabled")
        self.status.set("Disconnected")

    def toggle_rec(self):
        self.recording = not self.recording
        if self.recording:
            self.t0_rec = None
            self.rec_btn.config(text="Stop Recording")
        else:
            self.rec_btn.config(text="Start Recording")
        self.save_btn.config(state="normal" if self.rows else "disabled")

    def clear(self):
        self.rows.clear(); self.t0_rec = None
        self.save_btn.config(state="disabled")

    def save(self):
        if not self.rows:
            return
        f = filedialog.asksaveasfilename(defaultextension=".xlsx", filetypes=[("Excel", "*.xlsx")],
                                         initialfile=time.strftime("adc_%Y%m%d_%H%M%S.xlsx"))
        if not f:
            return
        cols = ["seq", "t_s", "dropped_before"] + [f"ch{i}" for i in range(N)]
        pd.DataFrame(self.rows, columns=cols).to_excel(f, index=False)
        self.status.set(f"Saved {len(self.rows)} rows to {f}")

    def tick(self):
        last = None
        while True:
            try:
                seq, t, gap, v = self.q.get_nowait()
            except queue.Empty:
                break
            last = v
            self.frames_total += 1; self.fps_n += 1; self.dropped += gap
            self.hist.append((t, *v))
            if self.recording:
                if self.t0_rec is None:
                    self.t0_rec = t
                self.rows.append([seq, round(t - self.t0_rec, 6), gap] + v)
                if len(self.rows) >= MAX_ROWS:
                    self.toggle_rec()
                    messagebox.showwarning("Excel limit", "Row limit reached - recording stopped.")

        if last:
            for i, (b, l) in enumerate(zip(self.bars, self.labels)):
                b.set_height(last[i]); l.set_position((i, last[i])); l.set_text(str(last[i]))
            h = np.array(self.hist)
            m = h[:, 0] >= h[-1, 0] - WINDOW_S
            for i, ln in enumerate(self.lines):
                ln.set_data(h[m, 0], h[m, i + 1])
            self.ax_ln.set_xlim(h[m, 0][0], max(h[m, 0][0] + 0.1, h[m, 0][-1]))
            self.canvas.draw_idle()

        now = time.time()
        if now - self.fps_t >= 1.0:
            self.fps = self.fps_n / (now - self.fps_t); self.fps_n = 0; self.fps_t = now
        if self.reader:
            if self.reader.error:
                err = self.reader.error; self.disconnect()
                messagebox.showerror("Serial error", err)
            else:
                self.status.set(
                    f"{'REC' if self.recording else 'Live'} | {self.fps:.0f} fps | frames {self.frames_total} | "
                    f"lost {self.dropped} | bad chk {self.reader.bad_chk} | recorded rows {len(self.rows)}")
        self.root.after(GUI_MS, self.tick)

    def on_close(self):
        if self.reader:
            self.reader.stop_evt.set()
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()