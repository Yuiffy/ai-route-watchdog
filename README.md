# AI Route Watchdog

Windows 本地路由健康巡检与客户端进程守护脚本：只在当前激活线路确实不可用时才触发组内故障切换，并在客户端被系统会话消息（如 Windows MSIX/AppX 更新其他应用时发出的 `WM_ENDSESSION`）误杀或意外退出后自动静默拉起。

## 核心特性

### 1. 低干扰轮换健康探测
- 默认每 **30 秒** 通过本地 HTTP 代理端口轮换探测一个目标服务（`OpenAI`、`ChatGPT`、`Gemini`、`OpenClaw`、`Telegram`），使用无认证的轻量 `HEAD` 请求，仅校验响应状态码，不调用任何模型推理接口。
- **单点优先、按需全扫**：正常情况下只验证当前已选线路，不探测备用线路。
- **瞬时抖动容错**：单次超时（5 秒）或瞬时 TLS 重置（`curl` 退出码 `35`）后先等待 2 秒复测同一线路；连续两次网络层失败才通过控制器 Named Pipe 触发策略组重测与按序切换，切换后还会复核当前目标服务是否真正恢复。
- **限流与服务端拒绝退避**：
  - `HTTP 429`：按 `Retry-After` 退避（至少 5 分钟）
  - `HTTP 401 / 403`：退避至少 10 分钟
  - 此类应用层状态不直接判定为线路断连，避免无意义反复全组扫描；退避期间其余服务按序继续巡检。
- **全组扫描冷却**：两次全组扫描至少间隔 60 秒；当策略组被手动固定线路（`fixed`）时自动暂停，取消固定后自动恢复。

### 2. 被动退出自动静默重拉（`AppRelauncher`）
- 通过内存级进程快照（Win32 `CreateToolhelp32Snapshot`，无弹窗、无额外子进程开销）检测客户端主进程是否存活。
- 当客户端因系统级 `WM_ENDSESSION`（`session-ending`）或意外闪退退出时：
  1. 延迟 `delay_seconds`（默认 3 秒）复核进程状态；
  2. 以独立进程组静默拉起客户端可执行文件；
  3. 轮询等待控制器 Named Pipe 就绪（默认最多 15 秒），写入 `clash_verge_relaunched` 事件；
  4. 进入 `cooldown_seconds`（默认 60 秒）重拉冷却期，防止异常死循环。
- **防误触避让**：
  - **主动退出不打扰**：当 `respect_manual_quit: true` 时，识别日志中的托盘/快捷键主动退出标记并进入 `paused_manual_quit`，不会与手动关闭冲突。
  - **系统关机/注销避让**：通过 `GetSystemMetrics(SM_SHUTTINGDOWN)` 检测真实关机/注销（`paused_system_shutting_down`）。
  - **应用自更新避让**：检测到安装包进程或启动更新日志时自动等待（`paused_app_updating`）。

## 目录结构

- `ai-current-watchdog.py`：巡检、故障切换与进程静默重拉主程序
- `clash-api.cjs`：Windows Named Pipe 控制器请求桥接脚本（Node.js）
- `settings.example.json`：配置模板（实际运行读取本地 `settings.json`，已被 `.gitignore` 忽略）
- `install-task.ps1`：一键注册并启动 Windows 登录自启计划任务

运行时在本地自动生成（不纳入版本控制）：
- `status.json`：最近一次巡检/重拉状态快照
- `events.jsonl` / `events.previous.jsonl`：自动轮转运行日志（上限 256 KB，不记录任何密钥、订阅地址或响应头/Cookie）
- `watchdog.lock`：单实例文件锁，防止重复启动

## 快速部署

1. **环境依赖**：Windows 10/11、Python 3.10+（带 `PyYAML`，`pip install pyyaml`）、Node.js。
2. **放置目录**：将本仓库克隆或放置于客户端数据目录下的 `ai-current-watchdog` 子目录。
3. **修改配置**：复制 `settings.example.json` 为 `settings.json`，确认 `node`、`auto_relaunch.executable` 及策略组名称 `group` 与本机一致。
4. **单次连通性测试**：
   ```powershell
   python .\ai-current-watchdog.py --once
   ```
5. **注册后台常驻计划任务**：
   ```powershell
   powershell -ExecutionPolicy Bypass -File .\install-task.ps1
   ```
