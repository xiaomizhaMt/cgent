"""只观察当前目标窗口。浏览器限制在可见文档子树，不把地址栏或开发者工具交给规划模型。"""
from comtypes import COMError


def task_access(u,api,root,win,mode,selected,value,pattern,Control):
    def nodes(el,kind,limit):
        rows=el.FindAll(u.TreeScope_Descendants,api.CreatePropertyCondition(u.UIA_ControlTypePropertyId,kind))
        for i in range(min(rows.Length,limit)):
            item=rows.GetElement(i)
            try:
                if not item.CurrentIsOffscreen and not item.CurrentIsPassword:yield item
            except (COMError,AttributeError):continue
    docs=list(nodes(root,u.UIA_DocumentControlTypeId,15))
    browser=win.exe.lower() in {"chrome.exe","msedge.exe","firefox.exe","brave.exe"}
    if browser and len(docs)>1:
        docs.sort(key=lambda d:max(0,d.CurrentBoundingRectangle.right-d.CurrentBoundingRectangle.left)*
                  max(0,d.CurrentBoundingRectangle.bottom-d.CurrentBoundingRectangle.top),reverse=True)
    if browser and not docs:
        if mode=="task_view":return {"controls":[],"text":"","title":win.title}
        raise ValueError("当前标签页没有可读文档，请重新选择窗口。")
    scope=docs[0] if browser else root
    if mode=="task_scroll":
        candidates=[scope,*nodes(scope,u.UIA_PaneControlTypeId,15),*nodes(scope,u.UIA_ListControlTypeId,15)]
        for node in candidates:
            try:
                sp=pattern(node,u.UIA_ScrollPatternId,u.IUIAutomationScrollPattern)
                if sp.CurrentVerticallyScrollable:
                    sp.Scroll(2,3 if value=="down" else 0);return True  # NoAmount, LargeIncrement / LargeDecrement
            except (COMError,ValueError,AttributeError):continue
        raise ValueError("这个窗口没有公开可用的滚动控件。")
    found=[]
    for kind,role in [(u.UIA_EditControlTypeId,"edit"),(u.UIA_ButtonControlTypeId,"button"),
                      (u.UIA_HyperlinkControlTypeId,"link"),(u.UIA_CheckBoxControlTypeId,"checkbox")]:
        for el in nodes(scope,kind,100):
            try:
                if not el.CurrentIsEnabled:continue
                name=(el.CurrentName or "").strip()[:130]
                item=Control(win,tuple(el.GetRuntimeId()),name,role)
                if mode=="task_view":
                    found.append(item)
                    if len(found)>=100:break
                    continue
                if item!=selected:continue
                if role=="edit":
                    setter=pattern(el,u.UIA_ValuePatternId,u.IUIAutomationValuePattern)
                    if mode=="task_value":return setter.CurrentValue==value
                    if setter.CurrentIsReadOnly:raise ValueError("所选控件只读。")
                    setter.SetValue(value);return setter.CurrentValue==value
                if role=="checkbox":
                    pattern(el,u.UIA_TogglePatternId,u.IUIAutomationTogglePattern).Toggle()
                else:pattern(el,u.UIA_InvokePatternId,u.IUIAutomationInvokePattern).Invoke()
                return True
            except (COMError,AttributeError):
                if mode!="task_view":raise ValueError("控件已变化或不支持这个动作。") from None
        if len(found)>=100:break
    if mode!="task_view":raise ValueError("目标控件已经变化。")
    text=""
    if docs:
        try:text=pattern(docs[0],u.UIA_TextPatternId,u.IUIAutomationTextPattern).DocumentRange.GetText(7000)
        except (COMError,AttributeError,ValueError):pass
    if not text:
        labels=[]
        for node in nodes(scope,u.UIA_TextControlTypeId,100):
            try:
                name=(node.CurrentName or "")[:250]
                if name:labels.append(name)
            except COMError:continue
        text="\n".join(labels)[:7000]
    return {"controls":found,"text":text or "","title":(scope.CurrentName or win.title)[:200]}
