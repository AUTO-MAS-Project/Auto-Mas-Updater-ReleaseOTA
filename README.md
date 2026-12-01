# Auto-Mas-Updater-ReleaseOTA

MaaEnd 发行包增量的独立生成、验证、发布仓库。安装与更新选择仍由 AUTO-MAS 主程序负责。

## MaaEnd 增量包（GitHub Range 的备用源）

MAS 优先直接从 GitHub 官方完整 ZIP 按 HTTP Range 重建。GitHub 路径不限起始版本，以 40% 读取量、3000 变化条目及网络条件决定是否回退。
GitHub 不支持区间、超时、
变化过大或重建失败时，再尝试本工作流发布的自建站字节增量；均不可用则全量。
两条路径最后都必须通过从 GitHub 独立取得的官方整包大小和 SHA256，不运行 MaaEnd。

工作流 **生成 MaaEnd 增量包与签名清单** 在本仓库 `main` 手动运行。输入目标官方标签
（留空选该通道最新版本）、架构 `x64` / `arm64` 和通道 `stable` / `beta`。
同时按北京时间每天 **03:25 和 15:25** 自动轮询 GitHub（UTC `25 7,19 * * *`），
每轮分别检查 x64 / arm64 的正式与测试通道，四个发布文件互不覆盖。
GitHub 定时任务可能排队延迟。检查附件上传状态、大小和官方 SHA256 均就绪后才开始制包；
对比下载站已发布清单的目标摘要、全部基准版本和基准摘要，无变化则跳过整包下载与制包。
同号正式基准后来补齐、附件被替换、发布失败或站点文件缺失，会在后续轮询重新处理；
只记录已公开发布的结果，不把 Action 启动或上传受理当成发布成功。
人工排查可勾选 `force` 重新制包；检查下载站时每个文件最多读取 32 MiB。
不再手选起始版本，发布器会从官方完整分页发行记录自动确定备用包范围（不限制 GitHub Range）：

- 正式目标只包含之前最近三个正式版，例如 `3.0.0 / 2.9.0 / 2.8.0 → 3.1.0`，更早版本全量。
- beta 必须有同号正式基准，例如 `3.1.0 → 3.1.0-beta.8`；客户端允许该正式版或同号更早 beta。
  `3.0.0` 不能增量升到它。`3.2.0-beta.8` 缺少 `3.2.0` 正式版时，发布空计划，客户端全量。
- beta 备用包以正式版为固定基准，客户端额外保留一份经过官方校验的正式 ZIP。
  在 b4 上用该基准重建完整 b8 ZIP，不往现有目录叠补丁。没有可信基准缓存时全量，
  不会为了获取基准而暗中下载一个大包。GitHub Range 则可以复用当前 beta 的缓存 ZIP。

发布器下载目标和最多三个基准官方 ZIP，分别验证官方 SHA256；各基准的旧数据区间独立，
目标新增字节池合并去重。发布前从每个基准重建并验证目标整包。
删除、改名、重复文件和被回退的内容通过重建目标完整快照处理，安装沿用 MAS 现有事务与用户文件保护。
协议 v2，旧客户端不识别时安全回退全量；v1 工具保留兼容测试，新客户端拒绝无版本范围的旧发布包。

产物先保留为 7 天的 Actions artifact，再用 `publish.py` 上传及公开回读校验。
任一计划不能节省流量或合并包超过 32 MiB 时，发布保留目标与基准范围的空计划，客户端全量；
清单记录全部基准 SHA256，下一次轮询在目标、基准及摘要均未变化时跳过，`force` 可重新尝试。
清单超过 512 KiB、其他生成/验证失败或凭据缺失仍报错，不替换已发布文件。
旧发布包与当前目标 SHA256 不匹配时客户端全量。
可重复同样输入重试；首次生成完成前空计划会让客户端安全回退全量。

在下载站 MaaEnd → ReleaseOTA 创建四个独立文件，键为 `maaend-{arch}-{channel}-delta`。
例如 x64 正式通道地址为
`https://data.auto-mas.top/api/v1/files/maaend/ReleaseOTA/maaend-x64-stable-delta/download`。
不要复用作业或养成快照的文件 ID 和密钥。

只需在本仓库 Actions Secret 配置 `AUTOMAS_MAAEND_DELTA_TOKEN`。
发布器固定只接受 `maaend / ReleaseOTA` 下上述四个文件键，首次上传自动创建目标文件，
后续通过公开元数据确认项目、分类、文件键后上传新版本。
站点公开接口不提供数字 ID，首次创建会在日志及步骤摘要中输出 ID；
发布器已内置四个公开文件的 ID（按 x64、arm64 顺序）：
[beta 首次创建记录](https://github.com/AUTO-MAS-Project/Auto-Mas-Updater-ReleaseOTA/actions/runs/43651682245)为 116、117，
[stable 首次创建记录](https://github.com/AUTO-MAS-Project/Auto-Mas-Updater-ReleaseOTA/actions/runs/44217782119)为 124、125。
仓库变量 `MAAEND_RELEASEOTA_FILE_IDS` 可按文件键覆盖或补充默认值；
例如旧配置 `{"maaend-x64-beta-delta":116}` 只指定 x64 beta，其余三项仍使用内置 ID。
该变量只应由仓库维护者根据创建响应配置；服务端仍按访问密钥检查分类权限。
密钥须限制为 MaaEnd 项目的 ReleaseOTA 分类；不会读取、创建或上传到其他分类。
首次创建使用小于 32 KiB 的空计划 ZIP，通过 curl multipart 建立文件记录；这段时间客户端全量。
实际增量包和后续版本复用下载站官方 `file_update.sh`，通过 TUS 每片 8 MiB 上传，
失败按服务器偏移续传，避免整包单次请求触发 Cloudflare 524。服务端验证 SHA256，
发布器还必须从公开下载地址重新读取整个增量包并验证 SHA256，才报告成功。
官方上传工具固定版本随仓库保存，并校验其 SHA256；凭证通过环境传递，不写入参数或源码。

主程序协议实现：[AUTO-MAS #1985](https://github.com/AUTO-MAS-Project/AUTO-MAS/pull/1985)（已合并）；
下载地址迁移：[AUTO-MAS #1992](https://github.com/AUTO-MAS-Project/AUTO-MAS/pull/1992)。
完整客户端说明：[MaaEnd 双路径增量更新](https://github.com/youngslin/AUTO-MAS/blob/fix/maaend-releaseota-repository/docs/maaend-incremental-update.md)。

## 迁移验收

- 本地生成、三基准合并与上传边界共 8 项测试通过。
- [首次真实制包与上传](https://github.com/AUTO-MAS-Project/Auto-Mas-Updater-ReleaseOTA/actions/runs/43601819918)
  完成官方整包校验和增量重建验证，x64 beta 产物为 15,277,016 字节，Actions artifact 已保留。
- [延长上传时限后的复核](https://github.com/AUTO-MAS-Project/Auto-Mas-Updater-ReleaseOTA/actions/runs/43602071959)
  显示文件已完整发送，但下载站源站返回 HTTP 524；本机对同一包的独立上传也复现该错误。
  当时尚未公开发布。
- [改用官方 TUS 后的真实发布](https://github.com/AUTO-MAS-Project/Auto-Mas-Updater-ReleaseOTA/actions/runs/43604645518)
  已成功：`v3.1.0 → v3.1.0-rc.1` x64 beta，15,277,016 字节，文件 ID 116、公开版本 v2。
  Actions 和本机独立公开回读均验证 SHA256 为
  `83a92254a305745e80dc073e598298aff087a7543d53983c57ab77e5d90cf494`。
- 原先整包 multipart 的超时不能靠延长客户端等待解决；现改用站点官方 TUS 工具。
  首次创建失败不自动重复 POST，分片允许受控重试；重跑先做公开摘要去重。

## 无旧 ZIP 的 MaaEnd 文件清单（协议 v1）

签名清单和现有拆包共用 **生成 MaaEnd 增量包与签名清单** 的定时与架构／通道矩阵，
但在独立作业运行：旧增量已是最新、缺少基准或生成失败，都不拦签名清单。
清单只需官方目标 ZIP，不下载旧包，不运行 MaaEnd。必须核对官方资产大小和 SHA-256。
在官方仓库配置 `MAAEND_MANIFEST_ENABLED=true` 后，定时任务自动发布清单；
手动运行额外勾选 `publish_manifest` 才同时发布。现有 v2 增量作业不变。
适配器端下载、预下载与安装不在本仓库实现。

- ZIP 封装只有两个条目：`manifest.json`（UTF-8 的原始签名字节）及
  `manifest.ed25519`（64 字节的原始 Ed25519 签名）。在官方仓库设置
  Secret `MAAEND_MANIFEST_PRIVATE_KEY`（PKCS#8 PEM）及变量 `MAAEND_MANIFEST_PUBLIC_KEY`
  （对应的 PEM 公钥）；客户端必须在自身发行版固定公钥，不接收清单提供的密钥。
  私钥只传给签名步骤，与下载站 Access Key 分开。
- 清单头包含 `version=1`、`mode=file-range`、`target_tag`、`arch`、
  `channel`、`asset_name`、`target_size`、`target_sha256`。条目包含
  `path`（ZIP 根相对路径、以 / 分隔）、解压后 `size` 和 `sha256`，
  ZIP 内压缩数据的零基 `offset` / `compressed_size`，以及压缩 `method`
  （0=stored、8=raw DEFLATE）。零长度条目不发起 Range。
- 客户端以独立获取的 GitHub 官方资产为权威，验签并核对完整身份（标签、架构、通道、
  资产名、大小和 SHA-256）。只从该官方资产读取区段；复用本地文件及下载的文件
  均以解压内容的大小和 SHA-256 验证，并在独立暂存区校验完整目标文件集。
  签名无效、清单缺失或身份不符均不可复用；由客户端走原完整包流程。
- GitHub Release 首选地址：
  `https://github.com/AUTO-MAS-Project/Auto-Mas-Updater-ReleaseOTA/releases/download/maaend-manifest-v1-{target_tag}-{arch}-{target_sha256}/maaend.manifest.zip`。
  其中 `arch` 为 `x86_64` / `aarch64`，摘要为完整 64 位十六进制。工作流不覆盖旧资产；
  已有资产通过固定公钥和身份验证后直接复用，不重新下载官方 ZIP。Release 不标为 latest。
- Data 站备选地址：
  `https://data.auto-mas.top/api/v1/files/maaend/ReleaseOTA/maaend-{arch}-{channel}-manifest/download`，
  这里的 `arch` 为 `x64` / `arm64`。独立槽位不覆盖 `*-delta`，只代表该通道的当前清单。
  Data 后端须部署按公开路径核验并上传的 `/api/v1/user/files/upload-targets/{project}/{category}/{key}`
  接口（上传路径另加 `/versions`）。维护者先在 Data 站创建四个对应清单槽位，为每个槽位单独
  创建仅授权该文件的 Access Key，并按架构、通道保存为
  `AUTOMAS_MAAEND_MANIFEST_X64_STABLE_TOKEN`、`AUTOMAS_MAAEND_MANIFEST_X64_BETA_TOKEN`、
  `AUTOMAS_MAAEND_MANIFEST_ARM64_STABLE_TOKEN`、`AUTOMAS_MAAEND_MANIFEST_ARM64_BETA_TOKEN`。
  不复用旧增量密钥，不需要配置清单的数字 ID。发版前以同一密钥核验项目、分组和文件键；
  接口未部署、目标不匹配或凭证未配置时，不发出 Data 上传请求，GitHub 发布不受影响。
  两处各自回读，Data 必须与已验签的同一产物逐字节一致。历史标签可以用 GitHub 精确地址；
  手动发布历史标签会更新 Data 通道槽，日常不要勾选发布历史标签。
- 客户端建议主动给 GitHub 清单一个短超时；404、超时或验签／身份不符就尝试 Data。
  Data 的验签或目标摘要不符也不能用，继续走现有下载备用路径。这个镜像只镜像清单，
  不托管官方 ZIP 字节；若 GitHub 的 ZIP Range 也失败，客户端应继续尝试原 Data 站增量包
  （在适用基准存在时），再走原全量回退，而不是用旧清单或跳过校验。
