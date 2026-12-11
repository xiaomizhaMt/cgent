"""微信可见界面的本地读取。先核验会话标题，再裁出聊天区；预览永不充当正文。"""
import asyncio
import ctypes
from ctypes import wintypes
from collections import Counter
from dataclasses import dataclass
import hashlib
import re
import unicodedata
from PIL import ImageChops
from .screen_text import recognize
from .windows_desktop import WindowsDesktop


MAIN_NAMES={"微信","wechat","weixin"}
def norm(s):return re.sub(r"\s+","",unicodedata.normalize("NFKC",s)).casefold()
def is_main(w):return w.exe.casefold() in {"wechat.exe","weixin.exe"} and norm(w.title) in MAIN_NAMES
def scaled(win):
    try:return max(.75,min(3,ctypes.windll.user32.GetDpiForWindow(wintypes.HWND(win.hwnd))/96))
    except AttributeError:return 1.
def dist(a,b):return sum(abs(x-y) for x,y in zip(a[:3],b[:3]))


def edge(im,axis,lo,hi,other0,other1,threshold=9):
    im=im.convert("RGB");pix=im.load()
    positions=[int(other0+(other1-other0)*i/36) for i in range(37)]
    def score(k):
        if axis=="x":return sum(dist(pix[k-2,j],pix[k+2,j])>=threshold for j in positions)
        return sum(dist(pix[j,k-2],pix[j,k+2])>=threshold for j in positions)
    best,n=-1,0
    for k in range(max(3,int(lo)),int(hi)):
        s=score(k)
        if s>best:best,n=s,k
    return n if best>=28 else None


def sidebar(im,scale):
    w,h=im.size
    rail=edge(im,"x",35*scale,min(105*scale,w*.17),h*.17,h*.83)
    divider=edge(im,"x",max(152*scale,w*.10),min(w*.54,570*scale),h*.17,h*.83)
    if not divider or not rail or divider-rail<112*scale:raise ValueError("无法确认微信会话列表边界，请恢复主窗口并停留在聊天页。")
    return rail,divider


def avatar_bands(im,rail,scale):
    w,h=im.size;pix=im.load();groups=[];start=None
    # 只以头像所在列定位行，不按联系人姓名或固定行号选择会话。
    for y in range(int(72*scale),h-int(5*scale)):
        base=pix[rail+int(4*scale),y]
        active=sum(dist(pix[rail+int(n*scale),y],base)>30 for n in range(15,45,3))>=4
        if active and start is None:start=y
        if not active and start is not None:
            if y-start>=12*scale:groups.append([start,y])
            start=None
    if start is not None:groups.append([start,h-1])
    merged=[]
    for a,b in groups:
        if merged and a-merged[-1][1]<=4*scale:merged[-1][1]=b
        else:merged.append([a,b])
    return [(a,b) for a,b in merged if 18*scale<=b-a<=53*scale]


@dataclass(frozen=True)
class SessionRow:
    name:str
    preview:str
    x:int
    y:int


class WechatScreen:
    def __init__(self,desktop=None):
        self.desktop=desktop or WindowsDesktop()
        self.cache={};self.last_method=""

    async def lines(self,im,box):
        crop=im.crop(box);key=(box,hashlib.blake2s(crop.tobytes(),digest_size=12).digest())
        if key not in self.cache:
            if len(self.cache)>=40:self.cache.pop(next(iter(self.cache)))
            self.cache[key]=await recognize(im,box)
        return self.cache[key]

    async def layout(self,win,im):
        w,h=im.size;s=scaled(win)
        rail,split=sidebar(im,s) if is_main(win) else (0,0)
        lines=await self.lines(im,(split+int(7*s),int(27*s),min(w-8,split+int(440*s)),min(int(81*s),h//4)))
        candidates=[l for l in lines if l.left<split+int(63*s) and l.bottom-l.top>=8*s and l.text.strip()]
        title=candidates[0].text.strip() if len(candidates)==1 else ""
        return rail,split,title,s

    async def sessions(self,win):
        if not is_main(win):raise ValueError("请选择微信主窗口。")
        im,rect=await self.desktop.frame(win)
        rail,col,title,s=await self.layout(win,im);w,h=im.size
        b=(rail+int(52*s),int(70*s),col-int(9*s),h-int(5*s))
        lines=await self.lines(im,b);rows=[]
        for a,z in avatar_bands(im,rail,s):
            mid=(a+z)/2
            names=[l for l in lines if abs((l.top+l.bottom)/2-(mid-9*s))<=7*s and l.left<rail+87*s]
            if not names:continue
            name=names[0].text.strip()
            name=re.sub(r"\s+(?:\d{1,2}:\d{2}|\d{1,2}/\d{1,2}|昨天|星期[一二三四五六日天])$","",name).strip()
            if not name or len(name)>60 or "…" in name or "..." in name:continue
            preview=next((l.text for l in lines if abs((l.top+l.bottom)/2-(mid+11*s))<=7*s and l.left<rail+90*s),"")
            rows.append(SessionRow(name,preview,round(rail+70*s),round(mid)))
        counts=Counter(norm(x.name) for x in rows)
        rows=[r for r in rows if counts[norm(r.name)]==1]
        avatar=im.crop((int(14*s),int(45*s),int(47*s),int(76*s))).resize((12,12))
        return rows,title,rect,hashlib.sha256(avatar.tobytes()).hexdigest()[:20]

    async def select(self,win,target,seal=None):
        rows,current,rect,avatar=await self.sessions(win)
        if seal and seal!=avatar:raise ValueError("微信账号外观已变化，请重新核对当前资料。")
        matches=[r for r in rows if norm(r.name)==norm(target)]
        if len(matches)!=1:raise ValueError("当前列表没有唯一匹配的会话，未切换。")
        if norm(current)!=norm(target):
            hit=matches[0]
            await self.desktop.pointer(win,dict(rect=rect,x=hit.x,y=hit.y),"click")
        for _ in range(6):
            im,_=await self.desktop.frame(win);_,_,header,_=await self.layout(win,im)
            if norm(header)==norm(target):return header
            await asyncio.sleep(.18)
        raise ValueError("切换后没有识别到指定会话标题，未读取正文。")

    async def read(self,win,target,*,seal=None):
        from .wechat_desktop import Bubble
        im,rect=await self.desktop.frame(win);rail,left,title,s=await self.layout(win,im);w,h=im.size
        if norm(title)!=norm(target):raise ValueError("微信当前会话已变化或标题不可辨认，未收录。")
        if seal and is_main(win):
            a=im.crop((int(14*s),int(45*s),int(47*s),int(76*s))).resize((12,12))
            if hashlib.sha256(a.tobytes()).hexdigest()[:20]!=seal:raise ValueError("微信资料已变化，请重新确认账号。")
        composer=edge(im,"y",h*.39,h*.9,left+(w-left)*.15,w-(w-left)*.09,threshold=7)
        if not composer:raise ValueError("未能分开消息区与输入区，不读取可能的草稿。")
        top=int(86*s);box=(left+int(5*s),top,w-int(5*s),composer-int(4*s))
        lines=await self.lines(im,box);seen=Counter();samples=[];pix=im.load()
        for l in lines:
            text=l.text.strip()
            if not text or re.fullmatch(r"(?:昨天|今天|星期[一二三四五六日天]|\d{1,4}[-/年.月]\d{1,2}(?:[-/月.]\d{1,2})?日?)?\s*\d{1,2}[:：]\d{2}",text):continue
            cx=(l.left+l.right)/2;cy=(l.top+l.bottom)//2
            rel=(cx-left)/(w-left)
            if .38<rel<.62 and len(text)<=18 and re.search(r"星期|上午|下午|[年月日]|\d:\d",text):continue
            green=any(g-r>33 and g-b>38 for r,g,b in (pix[min(w-1,max(left+1,l.left-i)),cy] for i in (2,4,7)))
            # 只在有气泡底色和对应侧头像纹理时判方向；文件卡片和系统消息保持未知。
            gutter=int(37*s);side=left+gutter if rel<.5 else w-gutter
            avatar=im.crop((max(left,side-int(12*s)),max(top,cy-int(10*s)),min(w,side+int(12*s)),min(composer,cy+int(10*s))))
            visible_avatar=bool(avatar.width and avatar.height and max(b-a for a,b in avatar.getextrema())>45)
            bg=pix[min(w-1,max(left+1,l.left-int(3*s))),cy]
            direction=("outgoing" if green and rel>.50 and visible_avatar else
                       "incoming" if rel<.50 and visible_avatar and min(bg)>244 and max(bg)-min(bg)<8 else "unknown")
            # OCR 行只能作为屏幕片段。相邻同向、同一文本列的连续行可合并。
            if samples and samples[-1][1]==direction and abs(samples[-1][2]-l.left)<8*s and 0<=l.top-samples[-1][3]<6*s:
                a=samples[-1];samples[-1]=(a[0]+"\n"+text,direction,l.left,l.bottom)
            else:samples.append((text,direction,l.left,l.bottom))
        out=[]
        for text,direction,*_ in samples:
            k=(norm(text),direction);idx=seen[k];seen[k]+=1
            out.append(Bubble(("screen",hashlib.sha256(repr(k).encode()).hexdigest()[:18],idx),text,direction))
        return out
