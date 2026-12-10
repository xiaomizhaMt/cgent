# 本机 SearXNG 搜索服务

使用官方 Docker 镜像部署，通过 `http://127.0.0.1:8888/` 访问。
此目录提供搜索服务的独立部署配置；Python 聊天支持 `/search 问题` 和模型自动判断联网，详见[项目说明](../../README.md#联网搜索)。

## 1. 打开 Docker Desktop

在 Windows 开始菜单打开 Docker Desktop，等待引擎运行。
使用 Linux 容器和 WSL 2 后端；已有 Ubuntu 可以保持停止状态。

在 VS Code 的 PowerShell 终端执行：

```powershell
docker info --format '{{.OSType}}'
```

返回 `linux` 后继续。若提示找不到 `dockerDesktopLinuxEngine`，说明 Docker 引擎尚未就绪。
这些命令不依赖 Conda，无需先运行 chat.py 或 qq_bot.py。

## 2. 启动搜索服务

```powershell
Set-Location -LiteralPath "$env:USERPROFILE\VSCode\llm\cgent\services\searxng"
docker compose up -d
docker compose ps
```

第一次启动会下载 SearXNG 镜像，耗时取决于网络。后续启动复用已有镜像。
当状态为 `Up` 时，打开浏览器访问：

<http://127.0.0.1:8888/>

在页面中输入一个普通关键词，例如 `Python`，确认能返回搜索结果。
这个端口与 SnowLuma 的 5099、OneBot 的 3001/3002、模型服务的 8766 分开。

## 3. 验证 Python 将使用的 JSON 接口

在同一个 PowerShell 终端执行：

```powershell
$searchResult = Invoke-RestMethod -Uri 'http://127.0.0.1:8888/search?q=Python&format=json' -TimeoutSec 45
$searchResult.results | Select-Object -First 3 title, url
```

出现标题和链接，说明本机接口和至少一个搜索来源可用。
若返回 JSON 但没有结果，可检查 `$searchResult.unresponsive_engines`；这与网页能否打开是两个不同检查。
搜索关键词会交给外部搜索引擎处理，本机部署并不代表可以离线搜索整个互联网。

本项目把 `config/settings.yml` 中 `outgoing.request_timeout` 设为 8 秒，
`max_request_timeout` 设为 10 秒；Python 端的 `WEB_SEARCH_REQUEST_TIMEOUT` 为 12 秒。
这是不同层次的等待时间：只增加 Python 超时，不会延长 SearXNG 内部对上游的等待。
较长等待可以容忍慢响应，也可能让出现故障的搜索等待更久；无法解决断网或验证码拦截。
修改容器配置后使用下面的重启命令使其生效。

## 4. 日常独立启停

以下命令在本目录运行：

| 操作 | 命令 |
| --- | --- |
| 启动 | `docker compose up -d` |
| 停止 | `docker compose stop` |
| 查看状态 | `docker compose ps` |
| 查看最近日志 | `docker compose logs --tail 60` |
| 修改 settings.yml 后重启 | `docker compose restart searxng` |

停止搜索服务不会停止 chat.py、qq_bot.py 或 SnowLuma。
配置使用 `restart: "no"`，Docker 重启后需要手动启动搜索。

也可以直接在 Docker Desktop 的 **Containers** 页面操作：

1. 找到 Compose 项目 `llm-search`，展开后可看到 `llm-search-searxng-1`。
2. 使用容器的 **Start / Stop / Restart** 按钮启动、停止或重启服务。
3. 点击容器名称进入详情，在 **Logs** 中查看日志；浏览器访问 `http://127.0.0.1:8888/` 进行搜索。

聚合搜索允许部分引擎失败。例如某个来源提示验证码或超时，只要其他来源返回结果，搜索仍可使用。
JSON 响应中的 `unresponsive_engines` 用来查看本次没有响应的来源。

## 文件与磁盘占用

| 文件或目录 | 用途 |
| --- | --- |
| `compose.yaml` | 容器、端口、日志轮转设置 |
| `config/settings.yml` | SearXNG 设置，已启用 HTML 与 JSON |
| `.env` | 本机随机密钥，由部署准备过程生成，已被项目忽略规则排除 |
| `data/` | 容器运行时缓存，首次启动后创建，已被项目忽略规则排除 |

Docker 的容器日志按约 5 MB 轮转，最多保留 2 个文件；这不限制镜像、缓存或整个 Docker 虚拟磁盘的大小。
镜像保存在 Docker 的数据目录，不会因为 Compose 文件位于本项目就自动改到这里。
如需减少 C 盘占用，在下载前通过 Docker Desktop 的 Settings → Resources → Advanced 确认磁盘镜像位置。

若将配置复制到另一台电脑，或 `.env` 丢失，可在本目录执行下面的初始化命令。
已有 `.env` 会保持原样：

```powershell
if (-not (Test-Path -LiteralPath '.env')) {
    $searchSecretBytes = New-Object byte[] 32
    $searchRng = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $searchRng.GetBytes($searchSecretBytes) } finally { $searchRng.Dispose() }
    $searchSecret = [System.BitConverter]::ToString($searchSecretBytes).Replace('-', '').ToLowerInvariant()
    [System.IO.File]::WriteAllText((Join-Path (Get-Location).Path '.env'), "SEARXNG_SECRET=$searchSecret`n")
    Remove-Variable searchSecret, searchSecretBytes
}
```

## 常见问题

| 现象 | 检查方向 |
| --- | --- |
| 无法连接 Docker 引擎 | 打开 Docker Desktop，等待启动，再执行 `docker info` |
| 下载镜像失败 | 查看 Docker 的网络或代理设置；浏览器能联网不一定代表 Docker 拉取正常 |
| 8888 端口占用 | 在 compose.yaml 修改左侧宿主机端口和 SEARXNG_BASE_URL，然后重新 `up -d` |
| 网页正常，JSON 返回 403 | 确认 `search.formats` 包含 `json`，保存后重启容器 |
| 网页正常，搜索超时或为空 | 检查容器访问上游搜索引擎的网络和代理、不可用引擎及日志 |

服务与 JSON 验证通过后，运行 chat.py，在本地聊天输入 `/search 问题`。
QQ 中的使用方式和开关见[项目说明](../../README.md#联网搜索)；修改 Python 配置后需重启对应入口。

## 官方资料

- [SearXNG 容器安装](https://docs.searxng.org/admin/installation-docker.html)
- [SearXNG 搜索 API](https://docs.searxng.org/dev/search_api.html)
- [SearXNG 服务设置](https://docs.searxng.org/admin/settings/settings_server.html)
- [Docker Desktop WSL 2 后端](https://docs.docker.com/desktop/features/wsl/)
- [Docker Desktop 容器操作](https://docs.docker.com/desktop/use-desktop/container/)
