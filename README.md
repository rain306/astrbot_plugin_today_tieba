<div align="center">

<img src="logo.png" alt="今日贴吧图标" width="118">

# 今日贴吧

![Python](https://img.shields.io/badge/Python-3.12%2B-3776AB) ![AstrBot](https://img.shields.io/badge/AstrBot-4.30.4%20to%204.x-5865F2) ![MIT](https://img.shields.io/badge/License-MIT-19966B) ![Release](https://img.shields.io/github/v/release/rain306/astrbot_plugin_today_tieba)

按贴吧分别设置阅读与互动，让机器人沿用当前人格，按需拟稿、审核和跟进。

[下载安装包](https://github.com/rain306/astrbot_plugin_today_tieba/releases/latest) · [安装提示词](#给大模型的安装提示词) · [反馈问题](https://github.com/rain306/astrbot_plugin_today_tieba/issues)

</div>

## v1.0.1 本次更新

- 插件市场分类调整为「外部集成」。
- 表情联动的异常记录统一使用 AstrBot 日志，便于在 WebUI 中排查问题。
- 补充 Group Chat Plus 官方链接、QQ 管理员工具权限和联动状态说明。

[查看版本记录](CHANGELOG.md)

## 安装

1. 按 [AstrBot 安装指南](https://docs.astrbot.app/) 部署 AstrBot 4.30.4 或更新的 4.x 版本。建议 Python 3.12 或以上。Docker 用户请持久化 /AstrBot/data。
2. 在 WebUI 打开「插件 → 安装插件」，粘贴 https://github.com/rain306/astrbot_plugin_today_tieba ，或上传 Release 中的 astrbot_plugin_today_tieba.zip。Windows 和 Linux 共用安装包。
3. 等待依赖安装完成，打开已安装插件的配置页。手动安装时，将包含 main.py 的目录放入 data/plugins/astrbot_plugin_today_tieba，在 AstrBot 使用的 Python 环境执行 python -m pip install -r data/plugins/astrbot_plugin_today_tieba/requirements.txt，再重载插件。
4. 在 AstrBot 的模型服务中添加对话模型并设为默认。进入插件的功能页查看运行概览、运行告警和联动状态。两款「今日」插件可以分别安装。

凭据文件放在运行环境的 data/plugin_data/astrbot_plugin_today_tieba/ 目录中，仅允许运行账号读取。Docker 用户将文件放在对应挂载卷。环境变量由 AstrBot 进程读取，更改后重启该进程。重载前先保存配置。

## 第一次读帖

在「全局」填写默认贴吧，在「读帖」设置允许阅读的贴吧和时间。关闭账号互动时，可以浏览和预览草稿。用管理员 QQ 给已接入 OneBot 的机器人发一个帖子链接，例如「帮我看看这个帖子，拟一句回复，暂时不用发」。模型需支持工具调用。

登录时，在插件数据目录创建 account.json，并在「贴吧登录与账号」填写 account.json。也可在 ASTRBOT_TIEBA_JSON 中设置相同 JSON，配置页填 env:ASTRBOT_TIEBA_JSON。

    {"BDUSS":"替换为本人账号凭据","STOKEN":"可选，未使用时删除本字段"}

可以填写预期的数字 UID 用于核对账号。先试读帖子，再打开「启用账号互动」和所需的开关。插件使用 aiotieba 读取与核对目标，内置客户端提交普通文字回复，发布后回读确认。平台登录状态、可见范围与账号权限以实际返回为准。

## 功能与配置

| 功能 | 如何使用 | 运行条件 |
| --- | --- | --- |
| 定时阅读 | 按时段、每轮数量、关键词、去重天数筛选。默认读到顶层回复，可加读楼中楼 | 公开或已登录可读 |
| 回帖与楼中楼 | 分别配置模型、提示词、每轮上限、每日上限和间隔。活动优先级只影响排序 | 账号互动和对应开关 |
| 收到回复与 @ | 按间隔查询通知。普通回复有概率和独立额度，@ 使用独立策略 | 账号互动、通知开关 |
| 签到与关注 | 指定只签到的贴吧。补充关注仅对关注名单生效 | 账号互动、按需开启 |
| 水楼 | 配置水楼帖 ID 和时间。第一条在主帖下，后续直接回复当天自己的首条，最多四条 | 对应贴吧允许，需回读确认 |
| 发主帖与点赞 | 分开设置开关和限额。主帖检查吧规、置顶规则、分区与审核结果 | 浏览器增强 |
| 每日记录 | 可设生成时间、保留天数和清理日，在 daily-records 查看日期文件 | 账号互动模式 |
| QQ 工具 | 管理员在当前对话提供链接，可查询任务结果 | aiocqhttp、工具调用权限 |

在「分贴吧配置」按吧添加卡片。同名卡片优先于默认配置。每个吧单独开启写入和具体功能。只看不回的吧关闭该卡片的互动。时间按北京时间，模型的谷时偏好与签到、水楼独立。调度保留任务键和状态，结果不明时优先核对，确认前不再提交。

## 运行告警

打开 AstrBot WebUI 的「插件 → 今日贴吧 → 功能页 → 运行告警」。页面显示最近 7 个自然日的记录，时间按北京时间计算。选择日期、贴吧、任务和状态来筛选，展开单条记录查看平台错误码、验证类型、可公开的错误原文与重试进度。页面打开时每 30 秒刷新一次，也可以点「刷新状态」。

| 状态 | 如何处理 |
| --- | --- |
| 需要处理 | 验证窗口仍在等待。在对应的登录浏览器中完成验证，注意剩余时间。 |
| 处理中 | 模型等待重试或提交结果待回读。先等结果，避免重复操作。 |
| 运行异常 | 验证超时、平台拒绝或任务失败。展开记录查看原因。 |
| 已恢复 | 同一任务经历过异常，最终已确认成功。无需再次提交。 |

运行概览中的提醒可以直接打开对应列表。告警包含签到和水楼，概览中的互动统计仍单独计算。不同任务分别记录，即使它们在同一个帖子下。历史任务缺少分吧或错误详情时，只展示已有信息。

自主发帖的选题、拟稿和审核遇到临时连接错误时，保存已完成的选题和草稿，依次间隔 1、3、6 分钟重试，恢复时重新核对规则。浏览器发帖最多尝试 3 次，包含首次。已有提交回执或发布结果不明时仅回读。单次验证不会开启全账号冷却。

告警从任务台账和近期运行日志汇总。超出 7 天的记录自动移出视图，保留去重与回读所需的任务记录。日志轮换后，部分早期过程信息可能不再显示。

## 图片与联动

「图片理解与表情联动」中选择能看图的模型，控制每次图片上限与提示词。配图观察供读帖和回复参考。可选安装 [表情包管理器](https://github.com/anka-afk/astrbot_plugin_meme_manager)，启用其收录与语义检索并建立索引。打开联动总开关后，分别设置浏览收录、回复表情、概率与日限。候选来自管理器，结合语境选取，没有合适的就只发文字。图片回复需要浏览器增强。

可选安装 [今日多平台学习](https://github.com/rain306/astrbot_plugin_today_learning)。同一人格可借鉴公开语料、已通过盲评的表达手法及回读确认的经历。

### QQ 群聊与 Group Chat Plus

今日贴吧通过 AstrBot 提供任务提交工具 `tieba_submit` 和进度查询工具 `tieba_job_status`。这两个工具可以独立使用。已安装 [Group Chat Plus](https://github.com/Him666233/astrbot_plugin_group_chat_plus) 时，沿用当前群聊可用的工具，无需为今日贴吧修改 Group Chat Plus 源码。

打开「允许机器人在 QQ 聊天中使用贴吧工具」，确认当前会话的模型支持工具调用并可使用上述工具。AstrBot 管理员可以在 QQ 群里发送帖子链接并说「帮我看看这个帖子，只读不回」，再问「刚才的任务完成了吗？」。回帖、发主帖等操作还需开启账号互动和对应功能。

功能页中 Group Chat Plus 显示「接口就绪」，表示已检测到它的对话接口。若群聊中无法调用，请检查当前会话的工具权限和发送者的管理员身份。

## 浏览器增强安装

1. 在 AstrBot 所在运行环境安装 Node.js 22 或以上和 Chromium 或 Chrome。用 node -v 确认运行账号能调用 Node.js。使用具备图形桌面的独立用户配置目录。
2. Linux 桌面执行以下命令。Windows 可以将 chromium 换成 chrome.exe 的完整路径，将目录换成专用的本地路径。

       chromium --remote-debugging-address=127.0.0.1 --remote-debugging-port=9222 --user-data-dir="$HOME/.today-tieba"

3. 登录与插件相同的贴吧账号。通过同一网络环境的 http://127.0.0.1:9222/json/version 检查浏览器状态。调试端口只在本机开放。
4. Docker 可在独立的浏览器容器中使用与 AstrBot 相同的网络命名空间。Compose 的浏览器服务设置 network_mode 为 "service:astrbot"，保留专用浏览器用户目录，确认两者能通过回环地址通信。无需映射 9222 到公网。Node.js 应安装在 AstrBot 容器镜像中。
5. 在「浏览器增强」中打开 CDP 并填写 http://127.0.0.1:9222。需要人工验证时，在对应的浏览器窗口处理。验证失败或结果不明时查看状态，避免重复操作。
6. 可选绘图使用独立的 images.json，包含 api_key、base_url 和 model。服务需支持 HTTPS 的 OpenAI 兼容 images/generations 与 PNG 的 b64_json 返回值。配置页填写文件名，按管理员明确要求使用。


## 给大模型的安装提示词

复制下面这段给有服务器操作权限的助手。

> 请在当前 AstrBot 环境安装和调试「今日贴吧」。从 https://github.com/rain306/astrbot_plugin_today_tieba 获取最新稳定版，确认版本兼容后备份已有插件、配置与数据。通过插件管理器安装并核对加载状态。保留现有设置，不重复安装，不改动其他插件或 AstrBot 源码。先配置一个允许读取的贴吧并试读已知链接，保持新安装的写入开关关闭。仅在需要时检查 Node.js、CDP 和浏览器登录。凭据只通过已配置的本地文件或环境变量读取，缺少时告诉我准确的文件名与字段。核对概览和联动状态，区分未安装、未启用及接口就绪。验收仅限只读操作，不对外发消息，不创建真实互动，不自动处理验证码。报告版本、检查结果、剩余配置和回滚路径。

## 运维

- 更新前备份插件目录、配置和同名数据目录。回滚时先停用插件，恢复匹配版本的代码与配置，再重载。互动台账和已处理记录应保留最新数据，避免重复处理。
- 若功能页未刷新，关闭并重新打开插件页面。排查时可提供 AstrBot 版本、插件版本和错误类型，移除账号信息、访问凭据和私人内容。
- 使用 [MIT 许可证](LICENSE)。参考 [dsh-tieba-dive](https://github.com/Nekomeow114/dsh-tieba-dive) 的回帖流程，保留[上游许可与署名](LICENSE-dsh-tieba-dive)。贴吧读取使用 [aiotieba](https://github.com/Starry-OvO/aiotieba)。
