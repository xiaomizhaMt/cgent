"""把当前一张网页或一个选定窗口转换成有时效的控件引用。没有任意脚本或 shell 动作。"""
import asyncio
import base64
import hashlib
from io import BytesIO
from urllib.parse import urlsplit
from .assistant_browser import read_controls, release_controls
from .vision import AttachedImage


def public_url(url):
    u=urlsplit(url)
    if u.scheme not in {"https","http"} or not u.hostname or u.username or u.password:
        raise ValueError("多步网页任务仅支持正常的 HTTP(S) 页面。")
    return f"{u.scheme}://{u.netloc}{u.path}"


def origin(url):
    u=urlsplit(public_url(url));return (u.scheme,u.hostname,u.port or (443 if u.scheme=="https" else 80))


class PageSurface:
    controls = ('a[href],button,input,textarea,select,[role="button"],[role="link"],[role="textbox"],'
                '[role="searchbox"],[role="checkbox"],[contenteditable="true"]')

    def __init__(self, browser):
        self.browser, self.page = browser, browser.page
        self.allowed = {origin(self.page.url)}
        self.label = ("Chrome" if browser.channel == "chrome" else "Edge") + " · " + public_url(self.page.url)
        self.refs = []
        self.previous = []
        self._preview = None, ""

    async def release(self):
        self._preview = None, ""
        obsolete = self.previous + self.refs
        self.previous, self.refs = [], []
        await release_controls(obsolete)

    async def observe(self):
        page = self.page
        if self.browser.page is not page or page.is_closed():
            raise ValueError("目标标签页已关闭或切换。")
        url = public_url(page.url)
        current = origin(url)
        if current not in self.allowed:
            raise ValueError("页面已转到未经确认的新站点，已暂停。")
        # 模型规划后还要比较前后两份控件，只有再早的引用可以释放。
        controls, view, _ = await asyncio.gather(
            read_controls(page, page.locator(self.controls), 180),
            page.locator("body").evaluate("""el => ({
                text: el.innerText.slice(0,10400), title: document.title.slice(0,320),
                scroll: Math.round(window.scrollY)
            })""", timeout=4000),
            release_controls(self.previous),
        )
        self.previous, self.refs = self.refs, []
        if self.browser.page is not page or page.is_closed() or public_url(page.url) != url:
            await release_controls(el for el, _ in controls)
            raise ValueError("页面已变化，请重新观察。")
        rows = []
        for i, (element, data) in enumerate(controls):
            href = data.pop("href")
            if href:
                try:
                    data["cross_origin"] = origin(href) != current
                    data["destination"] = public_url(href)
                except (ValueError, TypeError):
                    self.previous.append(element)
                    continue
            rows.append(data)
            self.refs.append(element)
            if len(rows) == 75:
                self.previous.extend(el for el, _ in controls[i + 1:])
                break
        return dict(title=view["title"][:160], url=url, controls=rows, text=view["text"][:5200], scroll=view["scroll"])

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
        # 静止页面只比较浏览器返回的 JPEG，跳过重复解码、缩放及编码。
        digest = hashlib.blake2s(data, digest_size=12).digest()
        if self._preview[0] != digest:
            image = await asyncio.to_thread(thumbnail, Image.open(BytesIO(data)))
            self._preview = digest, image
        return self._preview[1]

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
