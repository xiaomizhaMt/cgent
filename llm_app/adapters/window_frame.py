"""抓取指定 HWND 的单帧，适配使用合成渲染的应用。不会用整屏截图替代窗口。"""
from threading import Event
from PIL import Image


def usable(image):
    w,h=image.size
    if min(w,h)<20:return False
    crop=image.crop((w//12,h//12,w-w//12,h-h//12)).convert("L").resize((36,36))
    lo,hi=crop.getextrema()
    return hi-lo>8


def graphics_frame(hwnd):
    from windows_capture import WindowsCapture
    c=WindowsCapture(window_hwnd=int(hwnd),cursor_capture=False,secondary_window=False)
    done=Event();box=[]
    @c.event
    def on_frame_arrived(frame,capture_control):
        try:
            if not box and frame.width*frame.height<=32_000_000:
                box.append(Image.frombytes("RGB",(frame.width,frame.height),frame.frame_buffer.tobytes(),"raw","BGRX"))
        finally:capture_control.stop();done.set()
    @c.event
    def on_closed():done.set()
    control=c.start_free_threaded()
    try:
        if not done.wait(3) or not box or not usable(box[0]):raise ValueError("当前没有可读窗口画面，请恢复窗口后重试。")
        return box[0]
    finally:
        if not control.is_finished():control.stop()
