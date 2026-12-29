# CrystalFlow

无机晶体高通量初筛平台。访客可以在**贝叶斯优化**页逐轮查看模型、门槛、入围名单和三项评价指标。接入本地模型与公共材料库后，受邀用户可以提交应用需求、核对典型材料、运行筛选，在个人项目库下载报告与 CIF。

## 启动教学版

使用 Linux 和 Python 3.11 或更高版本。教学版使用合成分数，首次启动即可运行 Optuna，无需下载预训练权重或配置 API 密钥。

```bash
git clone https://github.com/jiec575757-lab/CrystalFlow.git
cd CrystalFlow
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m unittest discover -s tests
python app.py
```

打开 [概览](http://127.0.0.1:8766/) 或 [贝叶斯优化演示](http://127.0.0.1:8766/#lab)。在左侧切换轮次，查看同一批 6 个正对照和 8 个负对照在不同预测模型和门槛下的达标情况。蓝色和橙色表示两组对照，实色表示入围。教学数据、种子和选点记录见 [tutorial.py](tutorial.py) 与 [bayes.py](bayes.py)。

## 筛选与验收

进入**计算工作台**，用一次性邀请码注册。在「新建项目」中输入目标、单位和应用场景，选择全自动筛选或手动编辑。全自动模式默认使用多目标 TPE，用户可以在右侧接管方案。

1. 助手把需求转成候选范围和物理指标，按性质定义、方法、输入类型和单位匹配模型，从本地 Materials Project 索引选取可比的正负对照。
2. 系统按化学式分隔开发组和独立盲组。先跑开发组基线。三项未全部达标时，Optuna 用已有观测选择下一组兼容模型与系统建议门槛。建议门槛以 5% 为步长，最多调整 20%。用户给出的物理目标和验收线固定。
3. 开发组达标后冻结方案，独立盲组只验一次。样本不足、盲测失败或本次六轮用尽时暂停。继续优化沿用开发记录，盲组结果不参与选点。手动模式支持单独测试方案。
4. 正式计算分为候选池筛选和多目标性质筛选。第一步执行取材、几何检查和结构去重，第二步按晶体原构型计算性质并排序。报告包含筛选背景、目标和应用场景、筛选总材料池、筛选流程、筛选结果、补充说明。

经典材料测试后可在「选择已测方案」中回看每轮的每个版本，例如 r10 / v01。

- **继续优化**沿用当前项目设置，每次最多追加六轮前测，结束后停在选版页。已封存研究需重新预留独立盲组。
- **下一步 · 确定方案**预览所选版本的对照、三项指标、模型、取材范围和排序。确认后另开一轮，按原方案固定复核一次，再正式筛选并归档。报告标注「探索性正式筛选」，保留原始结论、盲测状态和待核记录。即使三项未达标或个别预测待核也可选用，前提是晶相身份可核验、正负对照各至少一项可判定，且任务卡、权重和材料快照校验通过。盲测与固定复核记录只供查阅。
- 预览和切换方案免费。提交一批优化或一次正式筛选各计一次计算额度。

| 指标 | 计算口径 | 默认验收线 |
|---|---|---:|
| 正对照召回率 | 达标正对照数 / 全部正对照数 | ≥ 80% |
| 负对照入围率 | 达标负对照数 / 全部负对照数 | ≤ 25% |
| 候选池压缩率 | 1 − 达标结构数 / 当前阶段输入数 | ≥ 50% |

报告分别标明开发组、盲组与正式候选池的分母。每个阶段满足全部筛选条件即入围，排名只决定展示顺序。旧任务卡中的 `shortlist` 仅供追溯。结构包包含全部达标结构。MP 对照可能与预训练数据重合，三项指标衡量初筛方案表现，材料性质仍需独立验证。

## 接入本机计算资源

仓库提供平台、筛选引擎和教学样例。运行正式筛选需要部署方提供已配置的模型适配器、权重、模型环境和匹配后的材料数据库。默认从仓库下的 `assets` 读取，也可以在启动前设置 `CRYSTALFLOW_MODEL_ROOT` 指向外部目录中的 `MODEL`。

```text
assets/
├── MODEL/
│   ├── registry/models.json
│   └── bin/
└── DATABASE/
    └── materials.sqlite3
```

- 模型登记表采用 `schema_version = 1`，包含 `models`、`weights`、`properties` 和 `summary`。标量筛选读取体相输出中的 `screen_alias`，按 [模型适配器](engine/models.py) 调用已安装的预测程序。任务卡示例见 [semiconductor.json](examples/semiconductor.json)。
- SQLite 材料库与 `MODEL` 同级，需具备 [结构和来源表](engine/materials.py)、`mp_catalog`、`mp_screening` 与 `mp_release`。匹配字段和选样逻辑见 [mp_plan.py](mp_plan.py)。公共库按只读方式挂载，每个项目在个人工作区建立计算快照。
- 本机语言助手可选。将 `CRYSTALFLOW_LLM_HOME` 指向含 `venv/bin/python` 和 `Qwen3-4B-Instruct-2507-Q4_K_M.gguf` 的目录，在该独立环境安装 `llama-cpp-python`。可在工作台手动切换本机助手。
- CMSG 默认关闭。仅在服务端的私有环境中设置 `CMSG_API_KEY` 和 `CRYSTALFLOW_ENABLE_CMSG=admin` 可为管理员开启 `gpt-6.3-astra`。`CRYSTALFLOW_ENABLE_CMSG=1` 会向所有已登录账号开放。已开通的账号默认使用 Astra 拟案，历史项目保留当时的助手记录。拟案会发送项目名、需求、已选指标和模型目录摘要。逐项调整还会发送匿名指标和备选方案。远端请求可能计费，TPE 选参和物性计算在本机执行。
- 注册信息、配额和项目默认存放于 `~/.local/share/crystalflow`。可设置 `CRYSTALFLOW_STATE` 指向私有可写目录。管理员命令、站点和隧道必须使用相同目录。

## 网页管理后台

在服务器的私有目录中生成管理员首次登录文件。文件由当前系统用户独占读取，请在仓库外保存。管理员身份只能通过本机命令创建，邀请注册的账号仅有普通计算权限。

```bash
python access.py bootstrap-admin --name admin --output "$HOME/crystalflow-first-login.txt"
```

打开[管理后台](http://127.0.0.1:8766/admin#activate)，选择「首次激活」，输入账号和一次性激活码，设置至少 12 个字符的登录密码。激活后用密码登录，可删除该文件。待激活时再次执行命令并指定一个新文件，可使旧码失效。已注册的账号无法通过该命令提权或重置密码。

在服务器启动环境中指定项目根目录和同步清单，再到「项目同步」点击「同步全部」。以下为两个项目的示例。命令行与网页使用同一同步逻辑和状态目录。

```bash
export CRYSTALFLOW_PROJECT_ROOT="$HOME/crystal-projects"
export CRYSTALFLOW_SYNC_PROJECTS=work1,work2
python access.py sync-projects
```

每个项目是根目录下的 `workN` 子目录，包含 `project.md`、六节 `统一筛选报告.md`、`rounds/rNN/round.md` 和报告中链接的 `入围结构.zip`。导入时核对结构包的 `queue.json`、CIF 编号、路径和 SHA-256。全批校验通过后一次写入私有数据库。重复同步仅更新内容有变化的项目，移出清单的历史归档仍可查阅。归档在管理员项目库中只读展示，独立于个人计算项目和额度。

「账号与邀请」用于签发或撤销单次邀请、停用或恢复普通账号、调整每人 24 小时的计算额度。「计算资源」显示运行和排队任务、CPU、内存及可用的 NVIDIA GPU 数据。

## 命令行管理邀请与计算额度

在服务所在主机执行管理命令。邀请码只显示一次，私下交给一位使用者。账号停用时注销其全部会话。

```bash
python access.py invite --hours 72
python access.py list
python access.py revoke 1
python access.py disable researcher
python access.py enable researcher
```

默认每账号滚动 24 小时可提交 4 次计算，同时最多 1 个排队或运行任务，最多保存 8 个项目。全站使用一个先进先出的计算队列，最多容纳 8 个任务。单次最多 1,000 个候选，单步超时 3,600 秒。可分别通过 `CRYSTALFLOW_DAILY`、`CRYSTALFLOW_PROJECTS`、`CRYSTALFLOW_QUEUE`、`CRYSTALFLOW_MAX_CANDIDATES` 和 `CRYSTALFLOW_STEP_SECONDS` 调整。通过 `python app.py` 启动单个 Waitress 服务进程。

## 临时 HTTPS 试运行

服务仅监听 `127.0.0.1:8766`。安装官方 [cloudflared](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/)，在另一个终端激活同一环境并运行以下命令。

```bash
python quick_tunnel.py
```

隧道把临时 HTTPS 地址写入状态目录的 `public-origin`。站点按该地址校验请求来源。停止隧道后本机仍可访问，重新启动隧道时地址可能变化。固定域名部署可以设置 `CRYSTALFLOW_ORIGIN` 为完整 HTTPS 来源，并让前置代理保留原始 Host。

访客可以查看模型与材料元数据。个人项目、报告、计算提交和结构下载要求登录。站点的 `/admin` 页面与平台共用登录会话，管理接口与同步归档均要求管理员权限。

## 授权

平台代码按 [MIT 许可证](LICENSE) 发布。第三方模型、权重、数据集和软件包遵循各自的许可与使用条款。
