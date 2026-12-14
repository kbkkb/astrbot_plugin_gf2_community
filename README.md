# astrbot_plugin_gf2_community

《少女前线2：追放》官方社区（[gf2-bbs.exiliumgf.com](https://gf2-bbs.exiliumgf.com/)）AstrBot 自动签到、每日社区任务与积分商城兑换插件。

## 核心特性

- **双鉴权自动回退**：
  - 优先使用浏览器 `Authorization` Token（不需明文存密码）；
  - 同时支持社区账号（手机号/邮箱自动识别）+ 密码按官网流程（MD5 + AES-128-CBC + URL-safe Base64）登录；
  - 若两者同时填写，当 Token 失效时自动回退账号密码重新登录并刷新缓存。
- **完整每日自动化**：
  - 每日社区签到（`POST /community/task/common_sign_in`）；
  - 按 `get_current_task_list` 剩余进度自动完成官方板块帖子浏览、点赞（优先未点赞帖）、分享任务；
  - 积分商城查询、手动指定 ID 兑换、按优先级自动兑换与可选限时商品自动兑换，内置 429 限流退避重试。
- **零原生加密依赖**：内置纯 Python FIPS-197 AES-128-CBC 实现（环境有 `pycryptodome` 时自动加速），只依赖 AstrBot 自带的 `aiohttp`。
- **内置每日定时与主动推送**：按北京时间定时自动运行，可通过 `/gf2 绑定推送` 一键将结果推送到当前群聊或私聊。

## 安装到 AstrBot

1. 将整个 `astrbot_plugin_gf2_community` 文件夹复制到 AstrBot 的插件目录：
   ```text
   AstrBot/data/plugins/astrbot_plugin_gf2_community/
   ```
2. 重启 AstrBot 或在管理面板重载插件。
3. 在 AstrBot WebUI -> **插件管理** -> **少前2社区自动签到助手** 中填写配置。

## 如何获取浏览器 Token（推荐）

1. 使用浏览器打开并登录 [《少女前线2：追放》官方社区](https://gf2-bbs.exiliumgf.com/)。
2. 按 `F12` 打开开发者工具，切换到 **Console（控制台）**。
3. 输入并回车执行：
   ```js
   localStorage.getItem('key')
   ```
4. 复制返回的字符串，粘贴到插件配置的 `auth_token` 字段中（即使不小心带了首尾引号插件也会自动清理）。

> 如希望 Token 过期后无需手动更新，可同时填写 `account`（手机号或邮箱）与 `password`。

## 指令列表

| 指令 | 说明 |
| --- | --- |
| `/gf2` 或 `/gf2 每日` | 执行完整流程：签到 + 每日任务 + 自动积分兑换 |
| `/gf2 签到` | 仅执行社区每日签到 |
| `/gf2 状态` | 查看社区昵称、等级、当前积分、任务进度、签到记录与定时状态 |
| `/gf2 兑换` | 查看积分商城商品列表（含实时 ID、消耗积分、周期与剩余次数） |
| `/gf2 兑换 <ID>` | 手动兑换指定 ID 的商品（如 `/gf2 兑换 1`） |
| `/gf2 兑换 自动` | 立即按配置的商品优先级执行一次自动兑换 |
| `/gf2 绑定推送` | 将当前群聊/私聊绑定为每日定时执行结果的推送目标 |
| `/gf2 解绑推送` | 取消定时推送 |
| `/gf2 帮助` | 查看指令说明与 Token 获取步骤 |

## 本地命令行验证（可选）

放入 AstrBot 前，可直接在本机测试（需环境中有 `aiohttp`）：

```powershell
cd d:\Work\Test\GF2\astrbot_plugin_gf2_community
python cli.py status --token "你的Token"
python cli.py shop --token "你的Token"
python cli.py daily --token "你的Token"
```
