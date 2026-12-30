# 从私有 ENV 文件准备机器人配置

在仓库根目录使用 Python 3.11 或以上版本。生成器只读本项目的 `.env` 和你指定的输入文件。它会生成现有程序能读的 TOML、JSON 和 Compose 文件。预览与[线上自动重载](#已启用的服务自动重载)相互独立。

## 第一次使用

1. 只在还没有 `.env` 时运行 `python -B deploy/configure.py init`。它会根据[空白模板](../.env.example)创建新文件，遇到已有文件会停止。
2. 编辑私有 `.env`。已有配置可以通过 `*_FILE` 引入。把密钥文件放在仓库外或 `.local/` 下，填路径即可。单个令牌或密码文件保存一行文本，其他文件按原本格式保存。
3. 从下面两种模式选一种，先检查，再输出到一个新目录。每次预览换一个目录名。也可给命令加 `--env-file` 指向另一份私有文件。

### Compose 部署预览

新装 QQ 需要 `CIRNO_OWNER_QQ` 和 `CIRNO_ONEBOT_TOKEN_FILE`。已有部署可用 `CIRNO_BOT_FILE`、`CIRNO_KOVI_FILE` 引入原件的私有副本，两个文件的管理员必须一致。模板第二组从 `CIRNO_QQ_IMAGE` 到 `CIRNO_CONFIG_VOLUME` 的九项必填，分别指定镜像、宿主机状态目录、局域网地址、四个外部网络和两个不同的卷。插件镜像可留空。

```sh
python -B deploy/configure.py check
python -B deploy/configure.py render --out .local/preview-a
docker compose --project-directory .local/preview-a --env-file .local/preview-a/.env -f .local/preview-a/compose.yaml config -q
```

最后一条只核对 Compose 结构。请使用未导出同名变量的终端，Compose 会优先使用进程环境。根目录的 `.env` 供生成器读取，输出目录的 `.env` 只含允许用于 Compose 插值的字段。不要将源文件设为容器的 `env_file`，也不要对预览直接执行 `up`。

| 要配置的功能 | 输入与输出 |
| --- | --- |
| 机器人与 OneBot | 在 `private/` 生成 `cirno.toml`、`kovi.conf.toml` 和 `persona/`。可指定两个人格文件及可选的 Kovi 插件配置。部署版保留 QQ、Codex 和只读沙箱。 |
| 维护 | `CIRNO_MAINTENANCE_FILE` 引入原 TOML。可覆盖设置群、自然语言开关和别名，生成 `private/maintenance.toml`。别名填 JSON 数组，如 `'["冰精"]'`。服务用户和主目录同时填写才生成服务单元。 |
| 管理台 | 使用 `CIRNO_WEB_LOGIN_FILE` 复用现有登录摘要。首次生成则配齐用户、密码文件、局域网地址、端口和网段，生成 `access/private/login.json`。已有登录文件和新凭据不能混用。 |
| 可选连接 | QQ 管理页中继须配齐四项 `CIRNO_QQ_WEB_*`，需要启用时填写 `COMPOSE_PROFILES=qq-web`。管理台 IPC 需要目录和 UID，其他可选 IPC 留空时不挂载。 |
| 签到和生活服务 | `CIRNO_PLUGINS_FILE` 引入完整的插件 JSON，也可提供平台标识及森空岛、网易云、电费三份分项 JSON。输出 `addons/settings/config.json`。扫码配置、公开博客配置按需单独提供。 |
| 表情网关 | 同时填写存储端点、公开目录和凭据文件。前两项以斜杠结尾，后者是包含两个字符串的 JSON 数组。输出留在 `private/emoji/`。 |
| 仓库与工房 | 按既有发布目标同时填 `CIRNO_GITHUB_OWNER` 和 `CIRNO_GITHUB_PROJECT`，项目名不含 `.git`。私有项目名须与公开项目名不同。可选署名绑定、隐私排除文件和工房目录。受信发布程序仍独立核验目标。生成器不会创建令牌、清空回执、推送或发手记。 |

### 独立运行预览

独立运行沿用 [cirno.example.toml](../cirno.example.toml)。只填机器人、所选渠道和模型相关项，清空部署专用项。

```sh
python -B deploy/configure.py check --standalone
python -B deploy/configure.py render --standalone --out .local/native-a
```

- `CIRNO_CHANNEL_BACKEND` 默认为 `qq_onebot`。选 `telegram` 时只输出 `cirno.toml`，留空 QQ 连接项。选 `both` 时需要两套渠道配置。
- Telegram 使用 `TELEGRAM_BOT_TOKEN_FILE` 和英文逗号分隔的 `CIRNO_TG_OWNER_IDS`，保留白名单。单独打开 `CIRNO_TELEGRAM_ENABLED` 时同样核验。
- `CIRNO_MODEL_BACKEND` 可选 `codex_app_server`、`agy_acp`、`claude_acp`、`openai_api` 或 `claude_api`。HTTP 后端需要相应密钥文件或原 TOML 中的密钥。更多参数通过 `CIRNO_BOT_FILE` 保留。

## 已启用的服务自动重载

在已登记的 Linux 部署上编辑部署目录的 `private/.env`，保留文件属主和 `0600` 权限。仓库里的示例、桌面预览、面板用于插值的精简文件和 `*_FILE` 指向的原件都不会触发自动部署。保存稳定两秒后，宿主机维护服务会校验整份输入，合并同一批改动。只改空白、注释或等效值不会重启服务。

| 修改项 | 生效方式 |
| --- | --- |
| `CIRNO_BLOG_HOST` | 下次读取公开博客时生效 |
| `CIRNO_MAINT_ALIASES` | 同步提及别名，只重建维护监听器 |
| `CIRNO_WEB_PORT` | 仅重启管理台，之后请用新端口访问 |
| `CIRNO_QQ_WEB_PORT` | 更新面板文件对应的端口，只重建已启用的管理页转发服务 |
| `CODEX_MODEL`、`CIRNO_OWNER_NAME`、`CIRNO_TIMEOUT_SECS`、`CIRNO_STREAM_IDLE_TIMEOUT_SECS`、`CIRNO_DEBOUNCE_TEXT_MS`、`CIRNO_DEBOUNCE_MAX_MS`、`CIRNO_SOUL_REFRESH_TURNS` | 主程序启动时读取，等绘图队列空闲后只重建主容器 |

维护任务、待确认的部署、发布和手记处理期间会延后应用。切换时沿用现有镜像和数据卷，禁止拉取镜像和启动依赖。权限、身份、密钥及其目标、外部网络、登录卷、镜像、发布目标和其他表外项目需要单独迁移。清空已登记字段或将它们与普通参数一起改动会保留整批原值。

维护目录的 `reload/status.json` 只显示状态、字段名、涉及的服务和时间。遇到 `invalid` 或 `migration_required`，请检查格式和变更范围，再保存完整的私有文件。服务检查失败会恢复原文件，并只恢复已经尝试切换的服务。看到 `recovery_required` 时，先检查服务和挂载，再用正确的私有文件重试。保留 `pending.json` 用于故障恢复，该文件可能含有待回退的原始配置，禁止上传。恢复上次参数时直接将相应值改回并保存。

### 受信服务首次登记

先备份配置并在隔离目录验证生成结果。把本版配置工具、对应模板和服务示例按仓库结构安装到维护目录的 `operator`，与受信程序分开。以维护用户创建权限为 `0700` 的 `reload` 目录，确保维护、工具与配置目录均仅本人可访问。维护空闲且服务已停止时，从受信程序所在目录执行下面的登记，再启动维护服务。登记会核对现有配置，不覆盖已有记录。

```sh
python3 -EsB - <<'PY'
import sys, controller, listener
sys.path.insert(0, str(controller.ROOT / "operator"))
from deploy.config_reload import Installation, Transaction
current = Installation(controller, listener.aliases)
print(Transaction(current, controller.ROOT / "reload").enroll())
PY
```

停用自动重载时，在维护空闲、没有未恢复事务时停止维护服务，将 `reload` 移到受保护的备份位置，再启动维护服务。手工迁移后核实当前配置和服务，再按首次登记步骤建立新基准。

## 填写规则和迁移边界

Windows 只接受本地磁盘上的普通文件和目录。不能填共享路径、网络盘、设备路径、目录联接或带上级跳转的路径。此限制针对生成器读写的文件，不影响容器内挂载路径。

- UTF-8，每行一个 `KEY=value`，注释单独起行。布尔值用 `true`、`false`。空值表示沿用已有输入或模板，未配置的可选服务可能跳过。含空格、井号、美元符号或 Windows 路径的值建议用单引号。双引号按 JSON 字符串解析。拒绝未知键、重复键和行内注释。不要用 shell 加载文件。
- 输入文件的相对路径以私有 `.env` 所在目录为准，`--out` 以当前目录为准。Linux 私有输入须归调用用户，建议文件权限 `0600`、目录 `0700`。不要使用符号链接或硬链接。Windows 请限制所在目录的访问权限。
- 生成器按字段解析并回读 TOML，保留受支持的未覆盖值，注释和排版会改变。发现管理员冲突、无效输入或不支持的格式会停止。输出含真实凭据时应与原件同等保护。仓库内只向 `.local/` 输出，Git 只保留空白示例。
- `check` 核对已提供的静态项，不登录、不测试外部服务。缺少的管理台、插件或网关配置要另行保留。管理台动态开关、授权、配额、会话、数据库、登录卷、证书、运行目录与发布历史沿用原系统。依赖锁和插件清单保留在源码中。
- 预览不会改动 DPanel。正式迁移前请单独备份面板文件、原配置和数据，核对挂载与运行用户权限，按[统一 Compose 运维说明](STACK.md)逐项切换。回退时恢复同一批原件和挂载。仅生成预览时无需回退服务。
