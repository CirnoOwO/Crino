# Cirno 插件白名单

仅用于单管理员的 OneBot 部署，保留 owner_private_only。管理台不授予普通聊天、维护、重启、登录、解绑或通知设置权限。原有管理员私聊和定时任务不依赖管理台。

## 使用

- 选择森空岛、网易云或重庆大学电费，按昵称、备注、群名或号码搜索。切换插件会保留未保存的勾选，保存时一起确认。
- 勾选好友允许其私聊调用该插件。使用的是管理员现有的绑定，好友能触发签到、读取对应的状态、记录或电费详情。只授权给愿意与其分享这些信息的人。
- 群内还要勾选该群。管理员也要选群。设置群仍只允许管理员。示例指令为 `/9 skd`、`/9 网易云签到`、`/9 电费`，可在指令前 @琪露诺。结果仅发给发言人的好友私聊，发送失败不会转发到群。
- 未保存时可以撤销。撤权后下一条指令生效，进行中的任务不受影响。未选群、临时会话、过期或错配的通讯录不能获得新权限。通讯录约每分钟刷新，超过三分钟未更新则停止共享。删除好友或退群时也应清除旧授权，防止重新加入时恢复。
- 管理台会话最长一小时。使用独立随机密码和 HTTPS，首次访问请通过独立渠道核对证书指纹。不要向公网转发端口。

## 部署

在主服务部署目录下建立独立的 access 目录，与 private 和 maintenance 同级。复制 compose.yaml 到该目录，复制 directory.py、web.py、index.html、ui.css、app.js 到其 code 子目录。预先创建 private、shared 子目录和 maintenance/route 下的 acl、presence 两个目录，仅运行用户可读写。主容器应只读挂载 route 目录并配置 CIRNO_DECISION_SOCKET 指向其中的决策套接字。调整 Compose 文件以适配本机运行用户、SnowLuma 容器名和带 Python 3.11 及 websockets 的基础镜像。

- 在 access/private 放置 lan.crt 和 lan.key，证书的 IP SAN 应匹配管理地址。login.json 需要 host（局域网 IPv4 地址）、port（端口号）、network（允许的局域网 CIDR）、user（独立用户名）、salt 和 hash。使用随机 16 字节盐和 hashlib.scrypt 计算 UTF-8 密码摘要，参数 n=2**15、r=8、p=1、maxmem=64*1024*1024、dklen=64。盐和摘要均以十六进制保存。私密文件权限设为 0600，不要放到源码树。
- 在部署的 access 目录执行 `docker compose -p cirno-access up -d`。修改登录信息或证书后重启 web。网关容器重建后重建 directory 以加入新的网络命名空间。
- directory 通过本机 OneBot 读取机器人身份、好友和群列表，仅在内存保留名称。web 通过本地套接字读取列表，不挂载 OneBot 凭据。名单写入 maintenance/route/acl/policy.json，当前关系写入 maintenance/route/presence/ids.json。两者含个人标识，不要提交。
- 紧急关闭共享时将 policy.json 移出 acl 并停用管理台。仅停止网页不会立即撤销已保存的授权。

## 测试

在源码 access 目录运行 `python3 -B -m unittest test_access`。check_routes.py 在候选机器人镜像中以无网络模式运行，使用临时目录、模拟 OneBot 与模拟插件服务，不连接实际账号。
