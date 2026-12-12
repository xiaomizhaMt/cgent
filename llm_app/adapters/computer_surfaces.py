"""把当前一张网页或一个选定窗口转换成有时效的控件引用。没有任意脚本或 shell 动作。"""
import asyncio
import base64
import hashlib
from io import BytesIO
from urllib.parse import urlsplit
from .vision import AttachedImage


def public_url(url):
    u=urlsplit(url)
    if u.scheme not in {"https","http"} or not u.hostname or u.username or u.password:
        raise ValueError("多步网页任务仅支持正常的 HTTP(S) 页面。")
    return f"{u.scheme}://{u.netloc}{u.path}"


def origin(url):
    u=urlsplit(public_url(url));return (u.scheme,u.hostname,u.port or (443 if u.scheme=="https" else 80))


class PageSurface:
    def __init__(self,browser):
        self.browser,self.page=browser,browser.page
        self.initial=origin(self.page.url)
        self.allowed={self.initial}
        self.label=("Chrome" if browser.channel=="chrome" else "Edge")+" · "+public_url(self.page.url)
        self.refs=[];self.spot=None

    async def observe(self):
        p=self.page
        if self.browser.page is not p or p.is_closed():raise ValueError("目标标签页已关闭或切换。")
        url=public_url(p.url)
        if origin(url) not in self.allowed:raise ValueError("页面已转到未经确认的新站点，已暂停。")
        # 只读取 DOM 的可见内容与语义，不读取密码或一般输入框的原值。
        els=await p.locator('a[href],button,input,textarea,select,[role="button"],[role="link"],[role="textbox"],[role="searchbox"],[role="checkbox"],[contenteditable="true"]').element_handles()
        refs=[];rows=[]
        for el in els[:180]:
            try:
                if not await el.is_visible() or not await el.is_enabled():continue
                d=await el.evaluate("""e=>{const tag=e.localName, t=(e.type||'').toLowerCase(),r=e.getAttribute('role')||'';
                   const label=e.getAttribute('aria-label')||[...(e.labels||[])].map(l=>l.innerText).join(' ')||
                     (e.getAttribute('aria-labelledby')||'').split(' ').map(k=>document.getElementById(k)?.innerText||'').join(' ').trim()||
                     (tag==='input'&&['button','submit'].includes(t)?e.value:'')||e.innerText||e.placeholder||e.title||e.name||r||tag;
                   const secret=t==='password'||['file','hidden'].includes(t)||/password|one-time-code|cc-|otp/i.test(e.autocomplete||'');
                   const kind=tag==='select'?'select':t==='checkbox'||r==='checkbox'?'checkbox':t==='radio'?'radio':
                     tag==='a'||r==='link'?'link':tag==='textarea'||e.isContentEditable||['textbox','searchbox'].includes(r)||
                     tag==='input'&&!['button','submit','reset','image'].includes(t)?'edit':'button';
                   return {name:label.trim().slice(0,130),kind,secret,form_submit:!!e.form&&['submit','image','reset'].includes(t),
                     href:tag==='a'?e.href:'',new_tab:e.target==='_blank',
                     ...(kind==='select'?{options:[...e.options].filter(o=>!o.disabled).map(o=>o.label).slice(0,32)}:{})};}""")
            except Exception:continue
            if d.pop("secret"):continue
            href=d.pop("href")
            if href:
                try:
                    d["cross_origin"]=origin(href)!=origin(url);d["destination"]=public_url(href)
                except (ValueError,TypeError):continue
            rows.append(d);refs.append(el)
            if len(rows)>=75:break
        self.refs=refs
        position=await p.evaluate("()=>Math.round(window.scrollY)")
        text=(await p.locator("body").inner_text(timeout=4000))[:5200]
        return dict(title=(await p.title())[:160],url=url,controls=rows,text=text,scroll=position)

    async def perform(self,step,item):
        p=self.page
        if self.browser.page is not p or p.is_closed() or origin(p.url) not in self.allowed:raise ValueError("标签页已变化。")
        if step.op=="scroll":
            await p.evaluate("(direction)=>window.scrollBy(0,direction*Math.max(160,window.innerHeight*.7))",1 if step.value=="down" else -1)
            return "已滚动页面"
        el=self.refs[step.index]
        if not await el.is_visible() or not await el.is_enabled():raise ValueError("目标已消失或不可用。")
        if step.op=="fill":
            if await el.evaluate("e=>e.type==='password'||e.type==='file'"):raise ValueError("字段类型已经改变。")
            await el.fill(step.value,timeout=4500)
            ok=await el.evaluate("(e,v)=>(e.value??e.innerText)===v",step.value)
            if not ok:raise ValueError("未能核实填写结果。")
            return "已核实填写「"+item["name"]+"」为 "+step.value
        if step.op=="select":
            await el.select_option(label=step.value,timeout=4500)
            if await el.evaluate("e=>e.selectedOptions[0]?.label")!=step.value:raise ValueError("未能核实所选项。")
            return "已核实选择 "+step.value
        if item.get("cross_origin"):self.allowed.add(origin(item["destination"]))
        if item.get("new_tab"):
            async with p.expect_popup(timeout=5000) as child:await el.click(timeout=4500)
            new=await child.value;await new.wait_for_load_state("domcontentloaded",timeout=6000)
            if origin(new.url) not in self.allowed:raise ValueError("新标签页站点与预览不符。")
            self.page=self.browser.page=new
        else:await el.click(timeout=4500)
        return "已点击「"+item["name"]+"」，需观察结果"

    async def picture(self):
        if self.browser.page is not self.page or self.page.is_closed() or origin(self.page.url) not in self.allowed:raise ValueError("页面已变化。")
        from PIL import Image
        data=await self.page.screenshot(type="png",timeout=5000,animations="disabled")
        im=Image.open(BytesIO(data)).convert("RGB");return image_info(im)

    async def preview(self):
        from PIL import Image
        page = self.page
        if self.browser.page is not page or page.is_closed() or origin(page.url) not in self.allowed:
            return ""
        mask = page.locator('input[type=password],input[autocomplete="one-time-code"]')
        data = await page.screenshot(type="jpeg", quality=54, timeout=1800, mask=[mask])
        if self.page is not page or self.browser.page is not page or origin(page.url) not in self.allowed:
            return ""
        return await asyncio.to_thread(thumbnail, Image.open(BytesIO(data)))

    async def point(self,x,y):
        size=await self.page.evaluate("()=>[window.innerWidth,window.innerHeight]")
        # 不在像素路径中填写凭据；点上如为密码／文件字段则交给用户。
        risky=await self.page.evaluate("([x,y])=>{const e=document.elementFromPoint(x,y);return !e||['password','file'].includes(e.type)||e.closest('iframe')!=null}",[size[0]*x,size[1]*y])
        if risky:raise ValueError("这个像素位置需要手动操作。")
        await self.page.mouse.click(size[0]*x,size[1]*y);return "已点击核对过的位置，需观察结果"


def thumbnail(im):
    im.thumbnail((540, 330))
    buffer = BytesIO()
    im.convert("RGB").save(buffer, "JPEG", quality=66)
    return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode()


def image_info(im):
    im.thumbnail((1200,850));b=BytesIO();im.save(b,"JPEG",quality=84)
    data=b.getvalue()
    return {"hash":hashlib.sha256(data).hexdigest(),"preview":"data:image/jpeg;base64,"+base64.b64encode(data).decode(),
            "image":AttachedImage("本轮目标窗口.jpg",data,"")}


class WindowSurface:
    def __init__(self,desktop,window):
        self.desktop,self.window=desktop,window;self.label=window.exe+" · "+window.title;self.refs=[];self.rect=None
    async def observe(self):
        live=next((w for w in await self.desktop.windows() if (w.pid,w.hwnd,w.exe)==(self.window.pid,self.window.hwnd,self.window.exe)),None)
        if live is None:raise ValueError("所选窗口已关闭或身份已变化。")
        self.window=live
        raw=await self.desktop.task_view(live)
        self.refs=raw["controls"]
        return dict(title=raw["title"],app=live.exe,text=raw["text"][:5200],controls=[
            {"name":c.name or "未命名控件","kind":c.kind,"id":".".join(map(str,c.runtime_id))} for c in self.refs])
    async def perform(self,step,item):
        if step.op=="scroll":
            await self.desktop.task_scroll(self.window,step.value);return "已滚动所选窗口"
        c=self.refs[step.index]
        await self.desktop.task_act(c,step.value)
        if step.op=="fill":
            if not await self.desktop.task_value(c,step.value):raise ValueError("窗口没有确认填写结果。")
            return "已核实填写「"+item["name"]+"」为 "+step.value
        return "已点击「"+item["name"]+"」，需观察结果"
    async def picture(self):
        im,rect=await self.desktop.frame(self.window)
        self.rect=rect;return image_info(im)
    async def preview(self):
        # 实时缩略图不改写用户核对过的点选坐标。
        im, _ = await self.desktop.frame(self.window)
        return await asyncio.to_thread(thumbnail, im)
    async def point(self,x,y):
        if not self.rect:raise ValueError("请重新截图。")
        a,b,c,d=self.rect
        await self.desktop.pointer(self.window,dict(rect=self.rect,x=int((c-a)*x),y=int((d-b)*y)),"click")
        return "已点击核对过的位置，需观察结果"
