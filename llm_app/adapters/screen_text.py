"""使用系统自带的 Windows OCR；像素只在本机内存中处理。"""
import asyncio
import re
from dataclasses import dataclass
from PIL import Image


@dataclass(frozen=True)
class Line:
    text:str
    left:int
    top:int
    right:int
    bottom:int


def join_words(parts):
    text=" ".join(parts)
    return re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])","",text).strip()


async def recognize(image, region=None):
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.globalization import Language
    from winrt.windows.graphics.imaging import SoftwareBitmap, BitmapPixelFormat, BitmapAlphaMode
    from winrt.windows.storage.streams import DataWriter
    x,y,x2,y2=region or (0,0,*image.size)
    if x2<=x or y2<=y:return []
    im=image.crop((x,y,x2,y2)).convert("RGBA")
    factor=min(2.0,OcrEngine.max_image_dimension/max(im.size))
    im=im.resize((max(1,round(im.width*factor)),max(1,round(im.height*factor))),Image.Resampling.BICUBIC)
    engine=OcrEngine.try_create_from_language(Language("zh-Hans-CN")) or OcrEngine.try_create_from_user_profile_languages()
    if engine is None:raise ValueError("本机没有可用的 Windows OCR 识别语言。")
    w=DataWriter();w.write_bytes(im.tobytes("raw","BGRA"));buf=w.detach_buffer()
    bitmap=SoftwareBitmap.create_copy_with_alpha_from_buffer(buf,BitmapPixelFormat.BGRA8,im.width,im.height,BitmapAlphaMode.IGNORE)
    try:
        result=await asyncio.wait_for(engine.recognize_async(bitmap),12)
        lines=[]
        for ln in result.lines:
            words=list(ln.words)
            if not words:continue
            rr=[v.bounding_rect for v in words]
            lines.append(Line(join_words(v.text for v in words),x+round(min(r.x for r in rr)/factor),
                              y+round(min(r.y for r in rr)/factor),x+round(max(r.x+r.width for r in rr)/factor),
                              y+round(max(r.y+r.height for r in rr)/factor)))
        return lines
    finally:bitmap.close();w.close()
