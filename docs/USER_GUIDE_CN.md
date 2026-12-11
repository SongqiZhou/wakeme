# 🔔 WakeMe（叫醒我）保姆级用户手册

[English User Guide](USER_GUIDE.md) · **简体中文用户手册** · [返回主页](../README_CN.md)

> **写给零命令行基础的用户**：跟着本手册从头到尾点一遍，**5 分钟**就能在浏览器里跑起属于你自己的全网盯梢情报官，不用写一行代码，也不用背任何命令。

---

## 目录

1. [准备工作：确认已安装 Python 3.10+](#1-准备工作确认已安装-python-310)
2. [下载 WakeMe 到本地电脑](#2-下载-wakeme-到本地电脑)
3. [启动 WakeMe 并打开网页控制台（macOS / Windows / Linux）](#3-启动-wakeme-并打开网页控制台)
4. [网页版 4 步上手（体验 Demo → 配大脑 → 配提醒 → 建任务）](#4-网页版-4-步上手全可视化操作)
5. [让 WakeMe 7×24 小时自动定时盯梢](#5-让-wakeme-724-小时自动定时盯梢)
6. [进阶用法：命令行速查 & 接入 Claude Code / Codex / Antigravity / mcpfs](#6-进阶用法命令行速查与-mcp-接入)
7. [常见问题与排障 FAQ](#7-常见问题与排障-faq)

---

## 1. 准备工作：确认已安装 Python 3.10+

WakeMe 运行只需要 **Python 3.10 或更高版本**（无需安装 Docker，无需安装 Node.js）。

- **macOS / Windows 用户**：如果电脑还没装 Python，去官网下载安装包一路点「下一步」即可：
  👉 https://www.python.org/downloads/
  > **Windows 用户注意**：安装界面底部务必勾选 **☑ Add python.exe to PATH**！
- **验证是否装好**（可选）：在终端 / 命令提示符里输入 `python3 --version`（Windows 输入 `python --version`），看到 `Python 3.10` 或更高版本号即可。

---

## 2. 下载 WakeMe 到本地电脑

### 方式 A：不会用 Git（推荐新手，纯鼠标操作）
1. 打开 GitHub 仓库页面：https://github.com/SongqiZhou/wakeme
2. 点击页面右上角绿色的 **`<> Code`** 按钮 → 选择 **`Download ZIP`**；
3. 将下载好的压缩包解压到你常用的目录（例如桌面或文档里的 `wakeme` 文件夹）。

### 方式 B：会用 Git（推荐，macOS 不会弹安全警告）
```bash
git clone https://github.com/SongqiZhou/wakeme.git
cd wakeme
```

---

## 3. 启动 WakeMe 并打开网页控制台

WakeMe 在 `launchers/` 文件夹里准备了**三平台一键启动器**。首次启动会自动在项目目录内创建独立虚拟环境 `.venv` 并安装依赖（约 1 分钟），之后每次启动只需 1 秒，并会自动为你打开浏览器访问 **`http://127.0.0.1:8765`**。

> **重要提示**：使用网页期间，请保持弹出的终端窗口不要关闭；关闭窗口即停止 WakeMe。

### 🍎 macOS 用户

在解压后的 `wakeme/launchers/` 文件夹里找到 `start_wakeme.command`：

- **如果你是用 `git clone` 下载的**：直接双击 `start_wakeme.command` 即可。
- **如果你是浏览器下载 ZIP 解压的**，首次双击会遇到 macOS 安全提示 *「Apple 无法验证“start_wakeme.command”是否包含恶意软件」*，这是正常现象，任选下面一种放行即可：
  - **纯鼠标放行（推荐）**：
    1. 弹窗点 **「完成」**（不要点移到废纸篓）；
    2. 打开 Mac **系统设置 → 隐私与安全性**，滑到最底部「安全性」一栏；
    3. 点击 *“已阻止使用 start_wakeme.command”* 旁边的 **「仍要打开」** 并验证指纹/密码，以后双击永久不再拦截。
  - **或者直接用终端一行启动（完全不弹窗）**：
    打开 macOS「终端（Terminal）」，输入 `bash `（注意后面有个空格），把 `start_wakeme.sh` 拖进终端窗口，按回车即可：
    ```bash
    bash launchers/start_wakeme.sh
    ```

### 🪟 Windows 用户

1. 进入 `wakeme\launchers\` 文件夹，双击 **`start_wakeme.bat`**；
2. 如果 Windows 弹出蓝色 SmartScreen 提示「Windows 已保护你的电脑」，点击 **「更多信息」→「仍要运行」**；
3. 等待首次依赖安装完成，浏览器会自动打开 `http://127.0.0.1:8765`。

### 🐧 Linux 用户

在项目目录下执行：
```bash
./launchers/start_wakeme.sh
```
*(若通过文件管理器双击，先右键 → 属性 → 勾选「允许作为程序执行」；Debian/Ubuntu 如提示缺少 venv，执行 `sudo apt install python3-venv` 后重跑即可。)*

### 💻 习惯命令行的开发者（任意系统通用）
```bash
cd wakeme
pip install -e .
wakeme ui --open
```

---

## 4. 网页版 4 步上手（全可视化操作）

浏览器打开 **`http://127.0.0.1:8765`** 后，右上角可以随时切换 **`EN | 中文`**。按下面 4 步点一遍就完全掌握了：

### 第 1 步：3 秒体验全流程（不用任何配置）
点击页面顶部的 **`▶ 一键体验 Demo`** 按钮：
- WakeMe 会在本地跑一遍完整的 3 步演练：**抓取基线 → 注入 7 类网页噪音被 L1 零 Token 拦截 → 竞品降价 `$99 → $49` + `v2.0.0` 发版触发右侧「高优先级」情报卡**。
- 你可以直接点击右侧情报卡展开查看「摘要 / 为何重要 / 建议行动 / 原文证据」。

### 第 2 步：给 WakeMe 选一个「AI 大脑」
点击右上角 **`⚙ 设置`** 打开网页设置中心：

- **选项 A：免 API Key，直接复用你已登录的 AI CLI（最省钱）**
  切换到 **「💻 本地免 Key CLI」** 标签页，能看到全部 10 个 CLI（Claude Code、Codex、Gemini、通义 Qwen Code、Kimi CLI、心流 iFlow、腾讯 CodeBuddy、OpenCode、Grok CLI、自定义 CLI）的安装与登录状态：
  - **还没安装？** 点卡片上的 **「一键安装」**，WakeMe 会替你执行官方安装命令并实时显示进度（可随时 **「取消」**），完成后卡片自动变为 **「已安装 ✔」**。多数 CLI 需要先装 [Node.js](https://nodejs.org/)，缺少时卡片会直接提示。
  - **Claude Code / Codex / Kimi CLI**：如果显示未登录，点 **「去登录」** → 网页会弹出官方授权链接和一次性设备码 → 点击链接去官网完成授权（如果提示回填授权码，直接贴回网页输入框）→ 状态自动变绿 **「已登录 ✔」** → 点击 **「设为大脑」** 和 **「测试」**！
  - **通义 Qwen Code / Gemini / 心流 iFlow / 腾讯 CodeBuddy / OpenCode / Grok**：点「去登录」会给出清晰的官方登录步骤（一键复制命令），登录后点刷新即可点击 **「设为大脑」**。
  - **自定义 CLI**：在最后一张卡片填入任意命令模板（如 `my-agent -p {prompt}`）即可接入。

- **选项 B：填写大模型 API Key（最适合服务器 7×24 运行）**
  切换到 **「🌐 大模型 API 配置」** 标签页：
  1. 点选厂商卡片（**DeepSeek、通义千问、Kimi、智谱 GLM、MiniMax、豆包、硅基流动、OpenAI、Anthropic、xAI Grok、Google Gemini、OpenRouter、Groq、本地 Ollama**，共 14 家），官方接口地址和推荐模型会自动填好；
  2. 粘贴你的 API Key → 点 **「保存并生效」**（立即热重载，无需重启！）；
  3. 点 **「测试连通」**，看到绿色成功和延迟毫秒数即配置完毕。

- **选项 C：暂时什么都不配**
  默认启用 **离线启发式判官（0 Token）**，依然可以自动拦截网页噪音，并精准捕获降价、版本号升级、CVE 漏洞和关键词变化。

### 第 3 步：选择「叫醒方式」（让消息发到你手机上）
在设置中心切换到 **「🔔 叫醒渠道与信息源」** 标签页，选一个或多个。前四种几秒钟就能配好：

| 渠道 | 怎么做 |
| :--- | :--- |
| **💻 本机桌面弹窗** | 打开开关即可。弹窗会出现在运行 WakeMe 的这台电脑上。 |
| **📱 ntfy**（苹果 / 安卓，免注册） | 安装 [ntfy App](https://ntfy.sh/)，点 **「随机生成一个私密名称」**，再到 App 里订阅这个名称。知道名称的人都能看到你的提醒，所以要起得别人猜不到。 |
| **📱 Bark**（iPhone） | 安装 [Bark](https://github.com/Finb/Bark)，复制 App 里显示的测试地址，粘贴进来。 |
| **💬 微信推送（Server酱）** | 在 [sct.ftqq.com](https://sct.ftqq.com/) 用微信扫码登录，复制 SendKey，粘贴进来。 |

填好后点 **「发送测试」**，确认能收到消息。

**开关**：每个渠道右上角都有。关闭后，所有监控都不再往这个渠道发消息，但地址和密钥会保留，随时可以重新打开。

新建的监控会使用全部已配置的渠道，已有监控保持创建时的渠道。如果 `wakeme daemon` 正在运行，改完渠道后请重启它。

团队聊天工具（卡片上的 **「获取方式」** 里也有步骤）：

- **飞书（推荐国内团队/个人）**：
  1. 在飞书群右上角点 **设置 → 群机器人 → 添加机器人 → 自定义机器人**；
  2. 复制得到的 **Webhook 地址**（如果开启了签名校验，也复制 **签名密钥 Secret**）；
  3. 贴进 WakeMe 网页设置 → 点 **「保存」** → 点 **「发送测试」**，飞书群立刻收到 `🔔 WakeMe 测试唤醒成功！`。
- **钉钉**：群设置 → 智能群助手 → 添加自定义机器人 → 复制 Webhook 与加签 Secret → 贴入保存并点「发送测试」。
- **Telegram**：找 `@BotFather` 创建 Bot 拿 `Bot Token`，填上你的 `Chat ID` → 保存并点「发送测试」。
- **Slack / Discord / 通用 Webhook / 本地 Markdown 日报**：同理直接填入保存即可。

### 第 4 步：部署你的第一个真实盯梢任务
关闭设置弹窗回到主界面，在顶部 **「部署新盯梢任务」** 栏里：
- **偷懒点法**：直接点输入框下方的**「快速开始」预设**（GitHub 发版 / Hacker News AI 热帖 / 降价 / 职位 / RSS），会自动填好描述、网址和频率，按需改个网址点 **「部署」** 即可！
- **说人话点法**：直接用中文或英文写你的想法，例如：
  - `盯紧 github://openai/codex 只要发新版本就叫醒我，每30分钟一次`
  - `盯紧 https://linear.app/pricing 只要降价或出新套餐就发飞书，每6小时一次`
  - `盯紧 hn://search?q=ai+agent&points=100 有重磅开源项目发布就叫醒我，每2小时一次`
  - `盯紧 x://@OpenAI，宣布新模型就叫醒我，每1小时一次`（需先[配置 X 数据来源](#盯住-xtwitter账号)）
- 部署后，在左侧「盯梢任务列表」点一次 **「立即巡检」** 采集首次基线；之后只要目标网页发生真正符合你意图的变化，就会立刻叫醒你！

**把「快速开始」变成你自己的：**
- 在监控卡片上点 **「★ 收藏」**，把这个监控存为预设。
- 点 **「+ 添加常用」** 自己写一个：名称、描述、可选的网址和检查频率。
- 点 **「×」** 移除任何预设，包括内置的。移除后不会自己回来；点 **「恢复默认」** 会找回内置预设，你自己的会保留。

### 继续追问（`💬 问情报官`）
- 点提醒卡片上的 **「追问详情」**，围绕这条提醒对话。WakeMe 已经备好它的完整报告、差异和页面的最新存档。可以点推荐问题，也可以自己输入，按回车发送。
- 点顶部的 **「💬 问情报官」**，可以就全部监控和最近的提醒提问，例如“今天最重要的是什么？”

由当前的 AI 大脑作答，所需的存档内容会发送给该 AI 服务。没有连接大脑时，WakeMe 直接摘录本地存档里的相关内容，不会向外发送。对话保存在你的电脑上，点 **「清空」** 即可删除。

### 盯住 X（Twitter）账号
网址写 `x://@OpenAI`、`https://x.com/OpenAI` 或 `https://twitter.com/OpenAI` 都可以。X 没有公开的订阅源，需要先在 **「⚙ 设置 → 🔔 叫醒渠道与信息源 → X（Twitter）」** 里配置一种来源，只需一次：
- **RSS 桥**：你自己部署的 [RSSHub](https://docs.rsshub.app/zh/) 地址（它的 X 路由需要在 RSSHub 一侧配置 X 登录信息），或你信任的 Nitter 站点。
- **官方 API**：在 [X 开发者平台](https://developer.x.com/) 获取 Bearer Token。X 会按自己的价目表对读取收费。

两种都配置时，优先使用官方 API。点赞和转发数的变化不会触发提醒。

---

## 5. 让 WakeMe 7×24 小时自动定时盯梢

理解这两个命令的区别非常重要：
- **`wakeme ui`**（以及双击启动器）：提供**网页控制大屏**，用来可视化配置、增删任务、查看情报、手动点「立即巡检」。
- **`wakeme daemon`**：**7×24 小时定时后台巡检引擎**，按每个任务设定的间隔（如每 30 分钟、每 6 小时）自动全网巡逻并在有事时发飞书/钉钉/Telegram 叫醒你。

### 在本机或 Linux 服务器上让它全天候自动运行
打开一个终端窗口（或服务器上的 `tmux` / `screen`），运行：
```bash
# 如果用双击启动器装的，直接用项目里的虚拟环境运行即可：
./.venv/bin/wakeme daemon

# 如果你已用 pip install -e . 全局安装：
wakeme daemon
```
> 两个进程共享同一个 SQLite 本地数据库（`~/.wakeme/wakeme.db`），你可以一边让 `wakeme daemon` 后台默默巡检，一边随时打开 `wakeme ui` 在网页里加任务和看战果！

---

## 6. 进阶用法：命令行速查与 MCP 接入

### 常用命令行速查
```bash
wakeme                         # 显示友好欢迎页与当前状态
wakeme init                    # 30 秒终端交互式配置向导
wakeme demo                    # 3 秒终端版离线双层漏斗演示
wakeme ui --open               # 启动网页控制台并自动打开浏览器
wakeme providers               # 查看本机可用的 14 个 API 预设与 10 个 AI CLI
wakeme templates               # 查看 5 个内置开箱盯梢模板
wakeme add --template hn-ai    # 一键用模板创建任务
wakeme list                    # 查看所有盯梢任务
wakeme run                     # 立即手动巡检全部到期任务
wakeme alerts                  # 查看历史情报简报
wakeme status                  # 查看总巡检次数与 L1 省下的 Token 数
wakeme --provider claude-cli run   # 临时指定某个免 Key CLI 大脑跑一次巡检
```

### 接入 Claude Code / Codex / Antigravity / Cursor（MCP）
在你的 AI 客户端 MCP 配置中加入：
```json
{
  "mcpServers": {
    "wakeme": {
      "command": "wakeme",
      "args": ["mcp"]
    }
  }
}
```
配置好后，你可以直接用聊天的方式指挥 AI：
> *“帮我用 WakeMe 盯紧 `github://anthropics/claude-code`，顺便看看今天有没有高危情报。”*

### 配合 `openai/mcpfs` 使用
WakeMe 根目录自带标准 [`SKILL.md`](../SKILL.md)，且 `wakeme mcp` 原生暴露只读 MCP 资源（`wakeme://alerts/latest.md`、`watches.json`、`status.json`）。挂载进 `mcpfs` 沙盒后，任何 Shell Agent 都可以直接 `cat` 读情报，而你的 API Key 和飞书密钥全程留在宿主机上零泄露。

---

## 7. 常见问题与排障 FAQ

<details>
<summary><b>Q1: macOS 提示「Apple 无法验证 start_wakeme.command 是否包含恶意软件」？</b></summary>

这是因为通过浏览器下载 ZIP 时，macOS 会给未经苹果付费公证的脚本打上隔离属性。
- **纯鼠标解决**：弹窗点「完成」→ 打开 **系统设置 → 隐私与安全性** → 滑到底部点 **「仍要打开」**；
- **终端一行解决**：在仓库目录下运行 `bash launchers/start_wakeme.sh`（完全不弹窗），或执行 `xattr -dr com.apple.quarantine launchers/start_wakeme.command`。
</details>

<details>
<summary><b>Q2: 提示找不到 Python 3.10+ 或 pip 安装失败？</b></summary>

1. 前往 https://www.python.org/downloads/ 安装 Python 3.10+（Windows 务必勾选 `Add python.exe to PATH`）；
2. Ubuntu / Debian 用户如果提示 `ensurepip` / `venv` 不可用，先运行 `sudo apt update && sudo apt install -y python3-venv`；
3. 网络较慢导致 pip 超时，可在终端设置国内镜像后再启动：
   `PIP_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple bash launchers/start_wakeme.sh`
</details>

<details>
<summary><b>Q3: 端口 8765 被其他程序占用了怎么办？</b></summary>

换一个端口启动即可：
- macOS / Linux：`WAKEME_PORT=9000 bash launchers/start_wakeme.sh`
- Windows：`set WAKEME_PORT=9000 && launchers\start_wakeme.bat`
- 命令行：`wakeme ui --port 9000 --open`
</details>

<details>
<summary><b>Q4: 我确定网页改了字，为什么 WakeMe 没有叫醒我？</b></summary>

这正是 WakeMe 帮你过滤噪音的设计！可能有两种原因：
1. **被 L1 门控拦截（0 Token）**：变化只涉及时间戳、页脚年份、在线人数、广告横幅、导航栏或空格重排；
2. **被 L2 判官抑制**：页面确实变了，但内容与你写的盯梢意图无关，或紧急度低于该任务的 `min_urgency` 阈值。
你可以在网页底部的 **「最近巡检日志」** 里清楚看到每一次巡检是被 `L1 拦截` 还是 `L2 抑制`。
</details>

<details>
<summary><b>Q5: 我的配置文件、密钥和数据库存在哪里？怎么备份或彻底清空？</b></summary>

所有数据默认只存在你本机用户目录的 **`~/.wakeme/`** 下（绝不上传任何第三方服务器）：
- `~/.wakeme/config.yaml` — 大脑与通知渠道配置（`0600` 仅本机用户可读）
- `~/.wakeme/wakeme.db` — 盯梢任务、历史快照与情报记录
- `~/.wakeme/briefings/` — 按天归档的 Markdown 情报简报

想彻底重置时，直接删除 `~/.wakeme/` 目录即可；也可以通过设置环境变量 `WAKEME_HOME=/your/path` 自定义数据目录。
</details>

<details>
<summary><b>Q6: 「一键安装」失败了怎么办？</b></summary>

- **提示「需要先安装 Node.js」**：到 https://nodejs.org/ 下载 LTS 版安装，重启 WakeMe 后再点 **「一键安装」**。（Kimi CLI 使用的是 [`uv`](https://docs.astral.sh/uv/getting-started/installation/)。）
- **提示「npm 没有全局目录的写入权限」**（用 Linux 系统包管理器装的 Node.js 常见）：在终端运行一次 `npm config set prefix ~/.npm-global`，再点 **「一键安装」**。无需 `sudo`，WakeMe 会自动识别该目录下的 CLI。
- **其他情况**：卡片日志里有 npm 的原始报错，例如网络不通或 Node.js 版本过低。
</details>

<details>
<summary><b>Q7: 看不到桌面弹窗？</b></summary>

- 弹窗只会出现在**运行 WakeMe 的那台电脑**上。部署在服务器或容器里时，请改用 ntfy 或 Bark。
- **Linux**：安装 `notify-send`（`sudo apt install libnotify-bin`），并在桌面会话里运行 WakeMe。
- **macOS / Windows**：在系统设置里允许通知（macOS 上是「脚本编辑器」，Windows 上是 *Windows PowerShell*），并确认没有开启专注模式或勿扰。
</details>

<details>
<summary><b>Q8: X 监控提示「监控 X（推特）需要二选一」？</b></summary>

先配置一种数据来源：RSS 桥或 X API 令牌，见[盯住 X（Twitter）账号](#盯住-xtwitter账号)。使用环境变量时，设置 `WAKEME_X_RSS_BASE` 或 `X_BEARER_TOKEN`，然后重启 WakeMe。
</details>

<details>
<summary><b>Q9: 「测试连通」提示模型不存在？</b></summary>

各厂商会定期下线旧模型。到厂商官网查一个当前可用的模型名，填入 **「模型（可选）」** 后点 **「保存并生效」** 即可（也可以设置 `WAKEME_LLM_MODEL`）。
</details>
