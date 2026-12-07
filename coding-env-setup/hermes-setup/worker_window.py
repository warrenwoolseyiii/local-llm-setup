"""Small native, read-only worker dashboard. All Tk operations stay on the main thread."""
from collections import deque
from queue import Empty, Full, Queue
from threading import Event, Lock, Thread
from typing import Union

from worker_gpu import sample_gpus

BG, PANEL, WELL = '#131c23', '#1d2b35', '#10181e'
TEXT, MUTED, EDGE = '#edf3f5', '#a2b3bf', '#31434f'
MINT, BLUE = '#74e1bc', '#82c6fc'


class TextScope:
    """Version the user's consent so in-flight text cannot reappear after hiding it."""
    def __init__(self, exchange, task):
        self.lock, self.original = Lock(), task
        self.current = (0, exchange, task)

    def request(self):
        with self.lock:
            return self.current

    def choose(self, visible, key):
        if visible and not key:
            return
        with self.lock:
            self.current = self.current[0]+1, visible, key if visible else self.original


def label(parent, text='', *, bg=BG, fg=TEXT, font: Union[str, tuple]='TkDefaultFont', **kw):
    import tkinter as tk
    return tk.Label(parent, text=text, bg=bg, fg=fg, font=font, anchor='w', bd=0, **kw)


class Metric:
    def __init__(self, parent, column, title, accent, ceiling=None):
        import tkinter as tk
        box = tk.Frame(parent, bg=PANEL, padx=12, pady=8)
        box.grid(row=0, column=column, sticky='nsew', padx=(0, 3) if not column else (3, 0))
        box.columnconfigure(1, weight=1)
        label(box, title, bg=PANEL, fg=accent, font=('TkDefaultFont', 9, 'bold')).grid(row=0,column=0,columnspan=2,sticky='w')
        self.value = tk.StringVar(box, 'n/a')
        label(box, bg=PANEL, textvariable=self.value, font=('TkFixedFont', 23, 'bold')).grid(row=1,column=0,sticky='w')
        self.plot = tk.Canvas(box, height=28, width=54, bg=PANEL, highlightthickness=0)
        self.plot.grid(row=1,column=1,sticky='ew',padx=(8,0))
        self.note = tk.StringVar(box, 'Awaiting sample')
        label(box, bg=PANEL, fg=MUTED, textvariable=self.note, font=('TkDefaultFont', 8)).grid(row=2,column=0,columnspan=2,sticky='ew')
        self.samples, self.color, self.ceiling = deque(maxlen=32), accent, ceiling
        self.plot.bind('<Configure>', lambda _event: self.draw())

    def set(self, value, display, note):
        self.value.set(display); self.note.set(note)
        self.samples.append(value)
        self.draw()

    def draw(self):
        c = self.plot
        c.delete('all')
        w, h = max(2, c.winfo_width()), max(4, c.winfo_height())
        c.create_line(0,h-2,w,h-2,fill=EDGE)
        scale = self.ceiling or max([1.0] + [v for v in self.samples if v is not None])
        last = None  # Leave a gap rather than drawing missing samples as zero.
        for i, v in enumerate(self.samples):
            if v is None:
                last = None; continue
            x = w-2-(len(self.samples)-1-i)*(w-4)/31
            y = h-3-min(v/scale, 1)*(h-6)
            if last is not None:
                c.create_line(*last,x,y,fill=self.color,width=2)
            else:
                c.create_oval(x-1,y-1,x+1,y+1,fill=self.color,outline='')
            last = (x,y)


class Dashboard:
    def __init__(self, root, model, local, host_only, exchange, scope=None):
        import tkinter as tk
        from tkinter import ttk
        self.local, self.previous, self.task_key = local, (), None
        root.title('Hermes Worker Monitor')
        root.geometry('560x380'); root.minsize(460,300)
        root.configure(bg=BG)
        banner = tk.Frame(root,bg=PANEL,padx=14,pady=8)
        banner.pack(fill='x')
        label(banner,'HERMES   /   WORKER MONITOR',bg=PANEL,fg=MINT,font=('TkDefaultFont',9,'bold')).pack(anchor='w')
        self.model_label = label(banner,model,bg=PANEL,font=('TkDefaultFont',15,'bold'),justify='left',wraplength=510)
        self.model_label.pack(fill='x',pady=(2,0))
        banner.bind('<Configure>',lambda e:self.model_label.configure(wraplength=max(200,e.width-32)))
        cards = tk.Frame(root,bg=BG); cards.pack(fill='x',padx=10,pady=(8,4))
        for n in (0,1): cards.columnconfigure(n,weight=1,uniform='metric')
        self.rate = Metric(cards,0,'DECODE  /  TOKENS PER SECOND',MINT)
        self.gpu = Metric(cards,1,'GPU  /  UTILIZATION',BLUE,100)
        bar = tk.Frame(root,bg=BG); bar.pack(fill='x',padx=12,pady=3)
        label(bar,'ACTIVITY',fg=MUTED,font=('TkDefaultFont',9,'bold')).pack(side='left')
        self.scope = scope or TextScope(exchange, None)
        self.visible = tk.BooleanVar(root,exchange)
        self.toggle = None
        if host_only:
            label(bar,'Host only',fg=MUTED,font=('TkDefaultFont',8)).pack(side='left',padx=9)
        else:
            self.toggle = tk.Checkbutton(bar,text='Show exchange',variable=self.visible,command=self.change_text,
                                         state='normal' if exchange else 'disabled',bg=BG,fg=MUTED,selectcolor=WELL,
                                         activebackground=BG,activeforeground=TEXT,highlightthickness=0,font=('TkDefaultFont',8))
            self.toggle.pack(side='left',padx=8)
        pinned = tk.BooleanVar(root,False)
        tk.Checkbutton(bar,text='Keep on top',variable=pinned,command=lambda:root.attributes('-topmost',pinned.get()),
                       bg=BG,fg=MUTED,selectcolor=WELL,activebackground=BG,activeforeground=TEXT,
                       highlightthickness=0,font=('TkDefaultFont',8)).pack(side='right')
        well = tk.Frame(root,bg=WELL); well.pack(fill='both',expand=True,padx=10)
        self.log = tk.Text(well,wrap='word',height=5,width=36,bg=WELL,fg=TEXT,insertbackground=TEXT,
                           font='TkFixedFont',padx=9,pady=6,relief='flat',bd=0,highlightthickness=0,state='disabled')
        scroll = ttk.Scrollbar(well,orient='vertical',command=self.log.yview)
        self.log.configure(yscrollcommand=scroll.set); scroll.pack(side='right',fill='y'); self.log.pack(fill='both',expand=True)
        self.log.tag_configure('time',foreground=MUTED); self.log.tag_configure('step',foreground=MINT)
        self.footer = tk.StringVar(root,'Connecting to Ollama…')
        label(root,textvariable=self.footer,fg=MUTED,font=('TkDefaultFont',8)).pack(fill='x',padx=12,pady=5)

    def change_text(self):
        self.scope.choose(self.visible.get(), self.task_key)
        self.log.configure(state='normal'); self.log.delete('1.0','end'); self.log.configure(state='disabled')
        self.previous = ()
        self.footer.set('Showing exchange for this task…' if self.visible.get() else 'Exchange hidden')

    def append(self, stamp, lines):
        if not lines:
            return
        follow = self.log.yview()[1] >= .99
        self.log.configure(state='normal')
        for line in lines:
            self.log.insert('end', stamp + '  ', 'time')
            self.log.insert('end', line+'\n', 'step' if line.startswith('Step:') else ())
        end = int(self.log.index('end-1c').split('.')[0])
        if end > 301: self.log.delete('1.0', f'{end-300}.0')
        self.log.configure(state='disabled')
        if follow: self.log.see('end')

    def render(self, frame, devices):
        rate = frame.rate
        phase = ', '.join(frame.phases) or 'no slot sample'
        self.rate.set(rate,'n/a' if rate is None else f'{rate:.1f}',f'Runner total · {phase}')
        if devices:
            idx, name, util = max(devices,key=lambda item:item[2])
            note = f'GPU {idx} · {name}' if len(devices)==1 else f'Busiest of {len(devices)} · GPU {idx}'
            self.gpu.set(util,f'{util}%',note)
        else:
            self.gpu.set(None,'n/a','No NVIDIA sample' if self.local else 'Remote host · not reported')
        messages = [frame.telemetry[0], *frame.events]
        if frame.phases: messages.insert(1, 'Runner: ' + phase)
        # Detailed diagnostics, not the continuously changing numeric slot counters.
        messages.extend(line for line in frame.telemetry[1:] if line.startswith('Live decode') or 'possible stall' in line)
        key = frame.key
        previous = self.previous if key == self.task_key else ()
        self.append(frame.stamp,[s for s in messages if s not in previous])
        self.previous, self.task_key = tuple(messages), key
        if self.toggle is not None:
            self.toggle.configure(state='normal' if key or self.visible.get() else 'disabled')
        self.footer.set('Updated ' + frame.stamp + ('   ·   '+frame.freshness if frame.freshness else '') + '   ·   Host-wide metrics')


def show_window(args, local, sample):
    """Return False if no GUI can be started. Closing it signals observation only."""
    try:
        import tkinter as tk
    except ImportError:
        return False
    try:
        root = tk.Tk()
    except tk.TclError:
        return False
    scope = TextScope(args.exchange,args.task)
    view = Dashboard(root,args.model,local,args.host_only,args.exchange,scope)
    cancelled, updates = Event(), Queue(maxsize=1)

    def collect():
        while not cancelled.is_set():
            epoch, exchange, task = scope.request()
            try:
                message = (epoch, sample(exchange,task), sample_gpus(local), None)
            except Exception as exc:
                message = (epoch, None, [], type(exc).__name__)
            try:
                updates.put_nowait(message)
            except Full:
                pass
            if cancelled.wait(args.interval): break

    def paint():
        try:
            epoch, frame, devices, error = updates.get_nowait()
            if epoch == scope.request()[0]:
                if error:
                    view.rate.set(None,'n/a','No sample'); view.gpu.set(None,'n/a','No sample')
                    view.footer.set(f'Sample unavailable ({error}); retrying…')
                else:
                    view.render(frame, devices)
        except Empty:
            pass
        except Exception as exc:
            view.footer.set(f'Display update failed ({type(exc).__name__}); retrying…')
        finally:
            if not cancelled.is_set(): root.after(100,paint)

    root.protocol('WM_DELETE_WINDOW', root.destroy)
    Thread(target=collect, name='monitor-sampler', daemon=True).start()
    root.after(0,paint)
    try:
        root.mainloop()
    finally:
        cancelled.set()
    return True
