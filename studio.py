"""Локальная студия озвучки. Python 3.10+, стандартная библиотека."""
import datetime, hashlib, io, json, os, queue, re, threading, wave, webbrowser, zipfile
from pathlib import Path
from urllib import request, error
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
import subprocess

ROOT = Path(__file__).resolve().parent
MODELS = ('s3-pro-free', 's3-pro', 's2.1-pro')
EXAMPLE = """Мира: Ты тоже слышишь, как кто-то стучит?
[пауза 650]
Лев: Это я. Открой окно.
Мира: Лёв, я на девятом этаже…"""

def parse(script):
    rows = []
    for no, raw in enumerate(script.splitlines(),1):
        s = raw.strip()
        if not s or s.startswith('#'): continue
        pause = re.fullmatch(r'\[пауза\s+(\d{1,5})\]',s,re.I)
        if pause:
            if not rows or int(pause[1])>10000: raise ValueError(f'Строка {no}: пауза после фразы, до 10 000 мс.')
            rows[-1]['pause']=int(pause[1])
            continue
        fields = re.split(r'\s*:\s*|\s+[—–-]\s+',s,maxsplit=1)
        if len(fields)!=2 or not all(fields): raise ValueError(f'Строка {no}: нужен формат Имя: текст')
        name, words=fields
        name=name.strip('* ').strip()
        if not name or len(name)>45 or len(words)>500: raise ValueError(f'Строка {no}: проверь имя и длину (до 500 символов на реплику).')
        rows.append(dict(role=name,text=words,pause=None))
    if not rows: raise ValueError('Вставь сценарий.')
    return rows

def voices(s):
    out={}
    for line in s.splitlines():
        if not line.strip():continue
        name,sep,ident=line.partition('=')
        name=name.strip()
        if not sep or not name or name in out: raise ValueError('Нужно по одной строке Имя = ID для каждого героя.')
        ident=ident.strip()
        if '://' in ident:
            match=re.search(r'(?<![a-fA-F0-9])[a-fA-F0-9]{32}(?![a-fA-F0-9])',ident)
            if not match: raise ValueError('Не вижу ID в ссылке для '+name)
            ident=match[0]
        if ident and not re.fullmatch('[a-zA-Z0-9_-]{1,128}',ident): raise ValueError('Проверь ID для '+name)
        out[name]=ident
    return out

class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self,*args): return None

def synth(key,model,ident,words):
    body=json.dumps(dict(text=words,reference_id=ident,format='wav',sample_rate=24000),ensure_ascii=False).encode()
    req=request.Request('https://api.fish.audio/v1/tts',data=body,headers={'Authorization':'Bearer '+key,'Content-Type':'application/json','model':model})
    msg={400:'Проверь модель, текст и ID.',401:'Проверь ключ API.',402:'Проверь баланс API.',403:'Нет доступа к голосу или синтезу.',404:'Голос или адрес не найден.',422:'Проверь параметры и ID.',429:'Лимит запросов. Продолжи позже.'}
    for attempt in range(3):
        try:
            with request.build_opener(NoRedirect()).open(req,timeout=120) as response:
                data=response.read(32*1024*1024+1)
            if len(data)>32*1024*1024: raise ValueError('Слишком длинная запись. Разбей фразу.')
            return data
        except error.HTTPError as ex:
            if ex.code in (429,500,502,503,504) and attempt<2:
                time.sleep(2**attempt); continue
            raise RuntimeError(f'Fish Audio HTTP {ex.code}. '+msg.get(ex.code,'Запрос отклонён. Проверь кабинет Fish Audio.')) from None
        except (OSError,ValueError):
            if attempt<2: time.sleep(2**attempt); continue
            raise RuntimeError('Не удалось получить ответ Fish Audio. Перед повтором проверь историю расходов API.') from None

def decode(data):
    try:
        with wave.open(io.BytesIO(data),'rb') as f:
            params=(f.getnchannels(),f.getsampwidth(),f.getframerate())
            pcm=f.readframes(1<<28)
    except (EOFError,wave.Error,ValueError,OverflowError):
        raise ValueError('Получен неподдерживаемый WAV. Проверь ответ Fish Audio.') from None
    if not pcm or params[0] not in (1,2) or params[1]!=2 or not 8000<=params[2]<=96000 or len(pcm)%(params[0]*2):
        raise ValueError('Нужен непустой WAV PCM 16 бит.')
    return params,pcm

def encode(params,pcm):
    stream=io.BytesIO()
    with wave.open(stream,'wb') as f:
        f.setparams((*params,0,'NONE','not compressed'));f.writeframes(pcm)
    return stream.getvalue()

def stamp(ms):
    h,m=divmod(ms,3600000);m,s=divmod(m,60000);s,ms=divmod(s,1000)
    return f'{h:02}:{m:02}:{s:02},{ms:03}'

def plan(rows,cast,model):
    if model not in MODELS:raise ValueError('Выбери модель.')
    for row in rows:
        role=row['role']
        if not cast.get(role): raise ValueError('Укажи ID голоса для '+role)
        raw=json.dumps([model,cast[role],row['text']]).encode()
        row['file']=ROOT/'cache'/(hashlib.sha256(raw).hexdigest()+'.wav')
    return rows

def render(rows,cast,key,model,gap,log,stop,fetch=synth,workers=4,progress=None):
    folder=ROOT/'output'/datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    folder.mkdir(parents=True);(ROOT/'cache').mkdir(exist_ok=True)
    to_fetch=[row for row in rows if not row['file'].exists()]
    fetched={}
    total=len(to_fetch)
    t0=time.monotonic()
    if total:
        def do(row):
            if stop.is_set(): raise ValueError('Остановлено. Полученные фразы остались в кэше.')
            data=fetch(key,model,cast[row['role']],row['text'])
            params,pcm=decode(data)
            return row['file'],params,pcm
        with ThreadPoolExecutor(max_workers=max(1,workers)) as ex:
            futs={ex.submit(do,row):row for row in to_fetch}
            done=0
            for fut in as_completed(futs):
                row=futs[fut]
                try:
                    path,params,pcm=fut.result()
                except Exception:
                    for f in futs: f.cancel()
                    raise
                tmp=path.with_suffix('.tmp');tmp.write_bytes(encode(params,pcm));tmp.replace(path)
                fetched[path]=(params,pcm)
                done+=1
                elapsed=time.monotonic()-t0
                eta=elapsed/done*(total-done) if done else 0
                log(f'{done} / {total}   {row["role"]}   синтез…   ~{int(eta)} с')
                if progress: progress(done,total,eta)
    records=[];subs=[];count=0;fmt=None;pcm_by_file={}
    for i,row in enumerate(rows,1):
        if stop.is_set():raise ValueError('Остановлено. Полученные фразы остались в кэше.')
        path=row['file'];role=row['role'];words=row['text']
        log(f'{i} / {len(rows)}   {role}   '+('из кэша' if path.exists() and path not in fetched else 'синтез…'))
        if path in fetched:
            params,pcm=fetched[path]
        else:
            params,pcm=decode(path.read_bytes())
        if not fmt:fmt=params
        if fmt!=params:raise ValueError('Форматы дорожек различаются. Отдельные записи сохранены.')
        channels,width,rate=fmt
        start=round(count*1000/rate);count+=len(pcm)//(channels*width);end=round(count*1000/rate)
        delay=row['pause'] if row['pause'] is not None else (gap if i<len(rows) else 0)
        silence=round(rate*delay/1000);count+=silence
        file=f'{i:03}.wav';(folder/file).write_bytes(encode(params,pcm))
        pcm_by_file[file]=pcm
        records.append(dict(role=role,text=words,file=file,start_ms=start,end_ms=end,pause_ms=delay))
        clean=re.sub(r'\[[^]]+\]','',words).strip() or words
        subs.append(f'{i}\n{stamp(start)} --> {stamp(end)}\n{clean}\n\n')
    with wave.open(str(folder/'mix.wav'),'wb') as f:
        f.setparams((*fmt,0,'NONE','not compressed'))
        for rec in records:
            f.writeframesraw(pcm_by_file[rec['file']])
            f.writeframesraw(bytes(round(rate*rec['pause_ms']/1000)*channels*width))
    (folder/'subtitles.srt').write_text(''.join(subs),encoding='utf-8-sig')
    (folder/'timeline.json').write_text(json.dumps(records,ensure_ascii=False,indent=2),encoding='utf8')
    with zipfile.ZipFile(folder/'episode.zip','w',zipfile.ZIP_DEFLATED) as z:
        for f in folder.iterdir():
            if f.suffix in ('.wav','.srt','.json'):z.write(f,f.name)
    if progress: progress(total,total,0)
    return folder

def app():
    import tkinter as tk
    from tkinter import ttk,messagebox,filedialog
    from tkinter.scrolledtext import ScrolledText
    root=tk.Tk();root.title('Дубль   /   Fish Audio');root.geometry('990x740');root.minsize(820,640)
    family='Segoe UI' if os.name=='nt' else 'DejaVu Sans'
    theme=dict(bg='#eff2f5',fg='#1c2938',box='#202938',status='#126254',btn=None)
    def apply_theme():
        root.configure(bg=theme['bg'])
        root.option_add('*Font',f'{{{family}}} 10')
    apply_theme()
    frame=tk.Frame(root,bg=theme['bg']);frame.pack(fill='both',expand=True,padx=22,pady=18)
    frame.columnconfigure(0,weight=3);frame.columnconfigure(1,weight=2);frame.rowconfigure(2,weight=1)
    def label(parent,text,size=10):
        return tk.Label(parent,text=text,bg=theme['bg'],fg=theme['fg'],font=(family,size,'bold'))
    label(frame,'Дубль   /   Озвучка серии',19).grid(row=0,column=0,sticky='w')
    ttk.Button(frame,text='Открыть голоса Fish Audio ↗',command=lambda:webbrowser.open('https://fish.audio/ru/discovery/')).grid(row=0,column=1,sticky='e')
    label(frame,'Сценарий   ·   Имя: реплика').grid(row=1,column=0,sticky='w',pady=10)
    label(frame,'Голоса   ·   Имя = ID или ссылка').grid(row=1,column=1,sticky='w')
    def editor(col):
        x=ScrolledText(frame,wrap='word',font=(family,12),width=42 if not col else 29,height=10,borderwidth=0,padx=14,pady=14,undo=True,spacing3=6,fg=theme['box'])
        x.grid(row=2,column=col,sticky='nsew',padx=(0,12 if not col else 0));return x
    script=editor(0);castbox=editor(1)
    def val(x):return x.get('1.0','end-1c')
    def put(x,s):x.delete('1.0','end');x.insert('1.0',s)
    project=ROOT/'project.json'
    if project.exists():
        try:
            d=json.loads(project.read_text(encoding='utf8'));put(script,d['script']);put(castbox,d['voices'])
        except Exception:messagebox.showerror('Проект','Проверь project.json. Сохрани его копию до перезаписи.')
    else:put(script,EXAMPLE);put(castbox,'Мира = \nЛев = ')
    status=tk.StringVar(value='Вставь сценарий и выбери «Найти роли». Ключ не сохраняется на диск.')
    def safe(fn):
        def run():
            try:fn()
            except Exception as e:messagebox.showerror('Дубль',str(e))
        return run
    def save():
        tmp=project.with_suffix('.tmp')
        tmp.write_text(json.dumps(dict(script=val(script),voices=val(castbox)),ensure_ascii=False,indent=2),encoding='utf8');tmp.replace(project)
        status.set('Сценарий и голоса сохранены в project.json')
    def roles():
        cast=voices(val(castbox))
        for row in parse(val(script)):cast.setdefault(row['role'],'')
        put(castbox,'\n'.join(f'{name} = {v}' for name,v in cast.items()))
    def load():
        path=filedialog.askopenfilename(filetypes=[('Сценарий','*.txt')])
        if path:put(script,Path(path).read_text(encoding='utf-8-sig'));roles()
    bar=tk.Frame(frame,bg=theme['bg']);bar.grid(row=3,columnspan=2,sticky='ew',pady=10)
    def btn(parent,text,fn):
        b=ttk.Button(parent,text=text,command=safe(fn));b.pack(side='left',padx=(0,7));return b
    btn(bar,'Открыть TXT',load);btn(bar,'Найти роли',roles);btn(bar,'Сохранить проект',save)
    btn(bar,'Папка записей',lambda:openfile(ROOT/'output'))
    settings=tk.Frame(frame,bg=theme['bg']);settings.grid(row=4,columnspan=2,sticky='ew',pady=6)
    label(settings,'Ключ API  ').pack(side='left')
    key=ttk.Entry(settings,show='•',width=22);key.pack(side='left',fill='x',expand=True);key.insert(0,os.getenv('FISH_API_KEY',''))
    label(settings,'   Модель  ').pack(side='left');model=ttk.Combobox(settings,state='readonly',values=MODELS,width=14);model.current(0);model.pack(side='left')
    label(settings,'   Пауза, мс  ').pack(side='left');gap=ttk.Spinbox(settings,from_=0,to=5000,increment=50,width=6);gap.set(250);gap.pack(side='left')
    label(settings,'   Потоки  ').pack(side='left');workers=ttk.Spinbox(settings,from_=1,to=8,increment=1,width=3);workers.set(4);workers.pack(side='left')
    actions=tk.Frame(frame,bg=theme['bg']);actions.grid(row=5,columnspan=2,sticky='ew',pady=14)
    events=queue.Queue();stop=threading.Event();last=[None];busy=[False]
    def openfile(path):
        if path is None or not path.exists():raise ValueError('Сначала сделай запись.')
        if os.name=='nt':os.startfile(str(path))
        else:subprocess.run(['xdg-open',str(path)])
    def start(test):
        if busy[0]:return
        rows=parse(val(script));cast=voices(val(castbox));m=model.get();secret=key.get().strip()
        if test:rows=rows[:1]
        plan(rows,cast,m);delay=int(gap.get())
        if not 0<=delay<=5000:raise ValueError('Пауза от 0 до 5000 мс.')
        new={x['file']:x['text'] for x in rows if not x['file'].exists()}
        if new and (not secret or not secret.isascii() or any(ch.isspace() for ch in secret)):raise ValueError('Введи ключ Fish Audio без пробелов.')
        size=sum(len(s.encode()) for s in new.values())
        if new and not messagebox.askokcancel('Отправить в Fish Audio?',f'{m} · новых запросов: {len(new)} · {size} байт текста.\n'+('Тестовый режим с лимитами.' if m==MODELS[0] else 'Платный API. Возможны списания по тарифу Fish Audio.')+'\nСервис получит текст и ID голосов.'):return
        save();busy[0]=True;stop.clear();status.set('Подготовка…');progress.set(0);progress.configure(maximum=max(1,len(new)))
        w=int(workers.get())
        def worker():
            try:events.put(('ok',render(rows,cast,secret,m,delay,lambda s:events.put(('log',s)),stop,workers=w,progress=lambda d,t,e:events.put(('progress',(d,t,e))))))
            except Exception as ex:events.put(('error',str(ex).replace(secret,'***') if secret else str(ex)))
        threading.Thread(target=worker,daemon=True).start()
    btn(actions,'Проба первой фразы',lambda:start(True));btn(actions,'Озвучить серию',lambda:start(False));btn(actions,'Стоп после фразы',stop.set)
    btn(actions,'Прослушать',lambda:openfile(last[0]/'mix.wav' if last[0] else None));btn(actions,'Открыть результат',lambda:openfile(last[0]))
    tk.Label(frame,textvariable=status,bg=theme['bg'],fg=theme['status'],anchor='w',wraplength=750,justify='left').grid(row=6,columnspan=2,sticky='ew')
    progress=ttk.Progressbar(frame,orient='horizontal',mode='determinate',maximum=1);progress.grid(row=7,columnspan=2,sticky='ew',pady=(6,0))
    def toggle_theme():
        if theme['bg']=='#eff2f5':
            theme.update(bg='#1e1f22',fg='#e6e6e6',box='#e6e6e6',status='#7ee0c7')
        else:
            theme.update(bg='#eff2f5',fg='#1c2938',box='#202938',status='#126254')
        apply_theme()
        for w in (frame,bar,settings,actions): w.configure(bg=theme['bg'])
        for w in frame.winfo_children():
            if isinstance(w,tk.Label): w.configure(bg=theme['bg'],fg=theme['fg'])
            elif isinstance(w,tk.Frame):
                w.configure(bg=theme['bg'])
                for c in w.winfo_children():
                    if isinstance(c,tk.Label): c.configure(bg=theme['bg'],fg=theme['fg'])
        status_label.configure(bg=theme['bg'],fg=theme['status'])
    btn(bar,'Тема',toggle_theme)
    status_label=tk.Label(frame,textvariable=status,bg=theme['bg'],fg=theme['status'],anchor='w',wraplength=750,justify='left')
    status_label.grid(row=6,columnspan=2,sticky='ew')
    def poll():
        while not events.empty():
            kind,data=events.get()
            if kind=='log':status.set(data);continue
            if kind=='progress':
                d,t,e=data;progress.configure(maximum=max(1,t),value=d)
                if t:status.set(f'Готово {d}/{t}  ·  осталось ~{int(e)} с')
                continue
            busy[0]=False
            if kind=='ok':last[0]=data;status.set('Готово  ·  '+str(data/'episode.zip'));progress.configure(value=progress['maximum'])
            else:status.set('Остановлено. Готовые реплики в кэше.');messagebox.showerror('Дубль',data)
        root.after(100,poll)
    def close():
        if busy[0]:stop.set();status.set('Дождись завершения текущего запроса и закрой окно ещё раз.');return
        root.destroy()
    root.protocol('WM_DELETE_WINDOW',close);poll();root.mainloop()
if __name__=='__main__':app()