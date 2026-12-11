"""Windows 保留端口变动时修复本项目所选账号的回环端口。不改系统保留范围或防火墙。"""

import json
import os
from pathlib import Path
import re
import socket
import subprocess
import tempfile
from urllib.parse import urlsplit, urlunsplit


def excluded_tcp_ports():
    if os.name != "nt":
        return set()
    system = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32" / "netsh.exe"
    result = subprocess.run(
        [str(system), "interface", "ipv4", "show", "excludedportrange", "protocol=tcp"],
        capture_output=True, timeout=8, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
    )
    if result.returncode:
        return set()
    ranges = re.findall(rb"(?m)^\s*(\d{1,5})[ \t]+(\d{1,5})[ \t]*\*?\s*$", result.stdout)
    return {p for a,b in ranges if 0<int(a)<=int(b)<=65535 for p in range(int(a),int(b)+1)}


def probe_bind(port):
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if hasattr(socket,"SO_EXCLUSIVEADDRUSE"):
                s.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
            s.bind(("127.0.0.1",port))
        return 0
    except OSError as exc:
        return getattr(exc,"winerror",0) or exc.errno


def repair_account_ports(directory, account, *, excluded=None, probe=probe_bind):
    """仅迁移已证实被 Windows 保留且不能绑定的端口；返回账号的新 WS 地址以及改动对照。"""
    uid, url=account
    if not str(uid).isdigit() or not url: return account, []
    u=urlsplit(url)
    if u.scheme!="ws" or u.hostname not in ("127.0.0.1","localhost"):return account,[]
    excluded=excluded_tcp_ports() if excluded is None else excluded
    if not excluded:return account,[]
    folder=Path(directory)/"config"; path=folder/f"onebot_{uid}.json"
    if not path.is_file():return account,[]
    original=path.read_bytes();cfg=json.loads(original.decode("utf-8-sig"))
    nets=cfg.get("networks",{});ws=nets.get("wsServers",[])
    def usable(n):
        return isinstance(n,dict) and n.get("enabled",True) is not False and n.get("host") in {"localhost","127.0.0.1"} and type(n.get("port")) is int
    selected=next((n for n in ws if usable(n) and n["port"]==u.port and (n.get("path") or "/")== (u.path or "/")),None)
    if selected is None:return account,[]
    reserved=set(excluded); replacements=[]
    for f in folder.glob("onebot_*.json"):
        try:other=json.loads(f.read_text(encoding="utf-8-sig"));groups=other.get("networks",{})
        except (ValueError,OSError):continue
        for k in ("wsServers","httpServers"):
            reserved.update(n["port"] for n in groups.get(k,[]) if isinstance(n,dict) and type(n.get("port")) is int)
    for kind,node in [("HTTP",n) for n in nets.get("httpServers",[])]+[("WS",selected)]:
        if not usable(node):continue
        old=node["port"]
        if old not in excluded or probe(old)!=10013:continue
        new=next((p for p in range(18880 if kind=="HTTP" else 18881,20000) if p not in reserved and probe(p)==0),None)
        if not new:raise ValueError("未找到可用的本机回环端口。")
        reserved.add(new);node["port"]=new;replacements.append((kind,old,new))
    if not replacements:return account,[]
    fd,tmp=tempfile.mkstemp(prefix=".cgent-onebot-",dir=folder,suffix=".tmp")
    try:
        with os.fdopen(fd,"w",encoding="utf8") as f:json.dump(cfg,f,ensure_ascii=False,indent=2)
        if path.read_bytes()!=original:raise ValueError("QQ 配置刚被其他程序修改，已取消此次端口调整。")
        os.replace(tmp,path)
    finally:Path(tmp).unlink(missing_ok=True)
    new=urlunsplit((u.scheme,f"{u.hostname}:{selected['port']}",u.path or "/","",""))
    return (uid,new),replacements
