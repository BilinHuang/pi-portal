# Pi Portal · 独立 Agent 任务

先发 00，等它提交本地 ci/base。01–08、11 可并行。09、10、12 依赖微信归档已提交到基线，缺少时先跳过。13 可独立做。等选中的任务结束后发 90。只有决定上传集成分支时才发 91。没有任务会推 main 或部署。

## 00 · 收拢现有 CI 和手机推送（起点）

```text
你的任务是直接实现并验证下面这一项，完成本地 Git 提交。项目是个人树莓派 Pi Portal。主仓库为 $HOME/Documents/WebApp/Pi/portal，不是上层 WebApp。技术栈为 FastAPI、SQLAlchemy、SQLite WAL、原生 JS、systemd 和 GitHub Actions。先读适用的 AGENTS.md、README、docs/ci-plan.md 和相关实现，核对实际接口。

只负责「00 收拢现有 CI 和手机推送」。分支 ci/base，独立目录 $HOME/Documents/WebApp/Pi/ci-worktrees/base。先核对 git status -sb、git branch 和 git worktree list。在主仓库用 git worktree add -b ci/base $HOME/Documents/WebApp/Pi/ci-worktrees/base main 创建。若 main 不存在或已有同名分支，先核对已有工作，绝不覆盖。

主工作区可能有其他人正在写的微信归档和 README。保留全部现有改动，不切换主工作区分支、不 stash、不 reset、不 clean、不改别人的文件。只在自己的 worktree 安装依赖和测试。禁止连接生产 Pi、运行真实部署、访问真实数据库或聊天记录、读取真实 .env 或 keys、发送通知、上传产物。用临时数据、假凭据和外部服务替身。注意导入 backend.app.main 就会建表，导入前隔离配置、文件、调度器和网络。

先检查主仓库 git status -sb、git diff --cached 和当前 main。以本地 main 当前已提交的 SHA 创建独立分支 ci/base。现有 CI 代码可能尚未提交，必须从主工作区逐一复制以下五个文件到新 worktree，已提交且一致的文件直接复用。检查更新脚本相对基线的 diff，混有其他修改时只移植 CI 相关片段。不可复制整个工作目录。
.github/workflows/ci.yml
scripts/pipeline_notify.py
scripts/update_pi.sh
backend/tests/test_pipeline_notify.py
docs/ci-plan.md
检查 main push、PR、手动触发和通知条件，PR 不接触密钥。确认 CI 失败能定位阶段，Bark 未配置、超时、非成功业务码不改变原始状态，部署成功必须通过 HTTP 检查。只做这五个文件必要的修正。运行工作流等价的语法检查、离线单测和 YAML 校验，能用 actionlint 时也运行。不要直接执行真实 update_pi.sh。交付可供其他 agent 从本地 ci/base 创建分支的基线。

优先用仓库现有 unittest 和 HTTPX 风格。用独立 Python 3.12 虚拟环境安装 backend/requirements.txt，执行目标测试和 python -m unittest discover -s backend/tests -v。检查实际发现的测试数量，不能通过删测试、放宽断言或静默跳过来变绿。新增测试先证明关键断言能发现错误。若暴露现有业务缺陷，保留复现证据并标明阻塞，不擅自更改产品规则。

检查 git diff --check、暂存区和 git status。只按明确文件路径 git add，禁止 git add . 或 -A。验证通过后做一个本地 commit，保留分支与 worktree，不合并、不 push、不开 PR、不部署。权限或依赖阻塞时保留成果并说明，不伪造通过或提交。最终列出基线 SHA、分支、worktree、提交 SHA、改动文件、实跑命令、通过/失败/跳过数和遗留问题；如无改动，不创建空提交。 建议提交信息为 ci(base): 收拢现有 CI 和手机推送。
```

## 01 · 空库启动与 API 冒烟（P0）

```text
你的任务是直接实现并验证下面这一项，完成本地 Git 提交。项目是个人树莓派 Pi Portal。主仓库为 $HOME/Documents/WebApp/Pi/portal，不是上层 WebApp。技术栈为 FastAPI、SQLAlchemy、SQLite WAL、原生 JS、systemd 和 GitHub Actions。先读适用的 AGENTS.md、README、docs/ci-plan.md 和相关实现，核对实际接口。

只负责「01 空库启动与 API 冒烟」。分支 ci/startup，独立目录 $HOME/Documents/WebApp/Pi/ci-worktrees/startup。先核对 git status -sb、git branch 和 git worktree list。确认本地 ci/base 已含 .github/workflows/ci.yml、scripts/pipeline_notify.py 和 docs/ci-plan.md，再执行 git worktree add -b ci/startup $HOME/Documents/WebApp/Pi/ci-worktrees/startup ci/base。若缺基线则明确报告依赖，不能改用 main 或远端旧代码。同名分支已存在时只在确认属于本任务且干净的原 worktree 续做，禁止覆盖。

主工作区可能有其他人正在写的微信归档和 README。保留全部现有改动，不切换主工作区分支、不 stash、不 reset、不 clean、不改别人的文件。只在自己的 worktree 安装依赖和测试。禁止连接生产 Pi、运行真实部署、访问真实数据库或聊天记录、读取真实 .env 或 keys、发送通知、上传产物。用临时数据、假凭据和外部服务替身。注意导入 backend.app.main 就会建表，导入前隔离配置、文件、调度器和网络。

只新增 backend/tests/test_portal_startup.py。阅读 backend/seed_data.py、backend/app/main.py 和数据库初始化逻辑。用临时目录和独立子进程执行真实初始化，连续运行两遍，再走 FastAPI lifespan 的进入和退出。验证空库可用、服务注册不重复、用户授权不被覆盖、首页及实际静态资源可访问、/api/v1/notify/health 返回正确类型、受限接口对匿名请求保持既有行为。模拟 systemd、推送和后台任务的外部副作用，验证关闭后不残留任务。重复执行两次检查隔离性。

优先用仓库现有 unittest 和 HTTPX 风格。用独立 Python 3.12 虚拟环境安装 backend/requirements.txt，执行目标测试和 python -m unittest discover -s backend/tests -v。检查实际发现的测试数量，不能通过删测试、放宽断言或静默跳过来变绿。新增测试先证明关键断言能发现错误。若暴露现有业务缺陷，保留复现证据并标明阻塞，不擅自更改产品规则。

检查 git diff --check、暂存区和 git status。只按明确文件路径 git add，禁止 git add . 或 -A。验证通过后做一个本地 commit，保留分支与 worktree，不合并、不 push、不开 PR、不部署。权限或依赖阻塞时保留成果并说明，不伪造通过或提交。最终列出基线 SHA、分支、worktree、提交 SHA、改动文件、实跑命令、通过/失败/跳过数和遗留问题；如无改动，不创建空提交。 建议提交信息为 test(startup): 空库启动与 API 冒烟。
```

## 02 · SQLite 历史迁移与幂等性（P0）

```text
你的任务是直接实现并验证下面这一项，完成本地 Git 提交。项目是个人树莓派 Pi Portal。主仓库为 $HOME/Documents/WebApp/Pi/portal，不是上层 WebApp。技术栈为 FastAPI、SQLAlchemy、SQLite WAL、原生 JS、systemd 和 GitHub Actions。先读适用的 AGENTS.md、README、docs/ci-plan.md 和相关实现，核对实际接口。

只负责「02 SQLite 历史迁移与幂等性」。分支 ci/migrations，独立目录 $HOME/Documents/WebApp/Pi/ci-worktrees/migrations。先核对 git status -sb、git branch 和 git worktree list。确认本地 ci/base 已含 .github/workflows/ci.yml、scripts/pipeline_notify.py 和 docs/ci-plan.md，再执行 git worktree add -b ci/migrations $HOME/Documents/WebApp/Pi/ci-worktrees/migrations ci/base。若缺基线则明确报告依赖，不能改用 main 或远端旧代码。同名分支已存在时只在确认属于本任务且干净的原 worktree 续做，禁止覆盖。

主工作区可能有其他人正在写的微信归档和 README。保留全部现有改动，不切换主工作区分支、不 stash、不 reset、不 clean、不改别人的文件。只在自己的 worktree 安装依赖和测试。禁止连接生产 Pi、运行真实部署、访问真实数据库或聊天记录、读取真实 .env 或 keys、发送通知、上传产物。用临时数据、假凭据和外部服务替身。注意导入 backend.app.main 就会建表，导入前隔离配置、文件、调度器和网络。

只新增 backend/tests/test_portal_migrations.py 和必要的合成 SQL fixture，放在 backend/tests/fixtures/portal_migrations/。对照 database.py、models.py、seed_data.py 和 test_tasks.py，手工构造真实支持的旧版表结构，不要直接用最新版 ORM 生成旧库。预置用户、授权、已使用兑换码、禁用任务和日志，按生产顺序升级两次。比对主键、关键值、行数、默认值、唯一性和外键，运行 integrity_check、foreign_key_check。区分明确要求清理的演示凭据与正常数据。测试必须覆盖原测试未覆盖的迁移。

优先用仓库现有 unittest 和 HTTPX 风格。用独立 Python 3.12 虚拟环境安装 backend/requirements.txt，执行目标测试和 python -m unittest discover -s backend/tests -v。检查实际发现的测试数量，不能通过删测试、放宽断言或静默跳过来变绿。新增测试先证明关键断言能发现错误。若暴露现有业务缺陷，保留复现证据并标明阻塞，不擅自更改产品规则。

检查 git diff --check、暂存区和 git status。只按明确文件路径 git add，禁止 git add . 或 -A。验证通过后做一个本地 commit，保留分支与 worktree，不合并、不 push、不开 PR、不部署。权限或依赖阻塞时保留成果并说明，不伪造通过或提交。最终列出基线 SHA、分支、worktree、提交 SHA、改动文件、实跑命令、通过/失败/跳过数和遗留问题；如无改动，不创建空提交。 建议提交信息为 test(migrations): SQLite 历史迁移与幂等性。
```

## 03 · 登录、权限和应用访问矩阵（P0）

```text
你的任务是直接实现并验证下面这一项，完成本地 Git 提交。项目是个人树莓派 Pi Portal。主仓库为 $HOME/Documents/WebApp/Pi/portal，不是上层 WebApp。技术栈为 FastAPI、SQLAlchemy、SQLite WAL、原生 JS、systemd 和 GitHub Actions。先读适用的 AGENTS.md、README、docs/ci-plan.md 和相关实现，核对实际接口。

只负责「03 登录、权限和应用访问矩阵」。分支 ci/permissions，独立目录 $HOME/Documents/WebApp/Pi/ci-worktrees/permissions。先核对 git status -sb、git branch 和 git worktree list。确认本地 ci/base 已含 .github/workflows/ci.yml、scripts/pipeline_notify.py 和 docs/ci-plan.md，再执行 git worktree add -b ci/permissions $HOME/Documents/WebApp/Pi/ci-worktrees/permissions ci/base。若缺基线则明确报告依赖，不能改用 main 或远端旧代码。同名分支已存在时只在确认属于本任务且干净的原 worktree 续做，禁止覆盖。

主工作区可能有其他人正在写的微信归档和 README。保留全部现有改动，不切换主工作区分支、不 stash、不 reset、不 clean、不改别人的文件。只在自己的 worktree 安装依赖和测试。禁止连接生产 Pi、运行真实部署、访问真实数据库或聊天记录、读取真实 .env 或 keys、发送通知、上传产物。用临时数据、假凭据和外部服务替身。注意导入 backend.app.main 就会建表，导入前隔离配置、文件、调度器和网络。

只新增 backend/tests/test_portal_permissions.py。阅读 auth、admin、services、native、dependencies 和 registry。按实际规则选一个已注册的受限应用。覆盖匿名、普通用户、仅有其他授权、已授权和管理员五种身份，分别测试列表可见性、页面、业务 API、管理操作。覆盖浏览器 Cookie 与原生 Bearer、过期令牌、退出和撤销权限后的行为。保留既有 404 隐藏语义，验证响应体无受限信息。对公开分享和独立 API 密钥按真实边界另作区分，不假设所有路由都用同一种鉴权。输出实际权限矩阵。

优先用仓库现有 unittest 和 HTTPX 风格。用独立 Python 3.12 虚拟环境安装 backend/requirements.txt，执行目标测试和 python -m unittest discover -s backend/tests -v。检查实际发现的测试数量，不能通过删测试、放宽断言或静默跳过来变绿。新增测试先证明关键断言能发现错误。若暴露现有业务缺陷，保留复现证据并标明阻塞，不擅自更改产品规则。

检查 git diff --check、暂存区和 git status。只按明确文件路径 git add，禁止 git add . 或 -A。验证通过后做一个本地 commit，保留分支与 worktree，不合并、不 push、不开 PR、不部署。权限或依赖阻塞时保留成果并说明，不伪造通过或提交。最终列出基线 SHA、分支、worktree、提交 SHA、改动文件、实跑命令、通过/失败/跳过数和遗留问题；如无改动，不创建空提交。 建议提交信息为 test(permissions): 登录、权限和应用访问矩阵。
```

## 04 · 兑换码边界和并发兑换（P0）

```text
你的任务是直接实现并验证下面这一项，完成本地 Git 提交。项目是个人树莓派 Pi Portal。主仓库为 $HOME/Documents/WebApp/Pi/portal，不是上层 WebApp。技术栈为 FastAPI、SQLAlchemy、SQLite WAL、原生 JS、systemd 和 GitHub Actions。先读适用的 AGENTS.md、README、docs/ci-plan.md 和相关实现，核对实际接口。

只负责「04 兑换码边界和并发兑换」。分支 ci/redemption，独立目录 $HOME/Documents/WebApp/Pi/ci-worktrees/redemption。先核对 git status -sb、git branch 和 git worktree list。确认本地 ci/base 已含 .github/workflows/ci.yml、scripts/pipeline_notify.py 和 docs/ci-plan.md，再执行 git worktree add -b ci/redemption $HOME/Documents/WebApp/Pi/ci-worktrees/redemption ci/base。若缺基线则明确报告依赖，不能改用 main 或远端旧代码。同名分支已存在时只在确认属于本任务且干净的原 worktree 续做，禁止覆盖。

主工作区可能有其他人正在写的微信归档和 README。保留全部现有改动，不切换主工作区分支、不 stash、不 reset、不 clean、不改别人的文件。只在自己的 worktree 安装依赖和测试。禁止连接生产 Pi、运行真实部署、访问真实数据库或聊天记录、读取真实 .env 或 keys、发送通知、上传产物。用临时数据、假凭据和外部服务替身。注意导入 backend.app.main 就会建表，导入前隔离配置、文件、调度器和网络。

只新增 backend/tests/test_redemption_races.py。核对真实兑换入口与事务边界。覆盖有效、过期、耗尽、重复兑换、无限次数和指定应用授权，按模型实际支持的规则断言。使用临时文件 SQLite WAL 和两个独立连接、两个用户并发争用最后一次名额，使用屏障和超时而非靠 sleep。验证仅一次有效新增、计数不超限、失败事务没有残留且不会返回未处理异常。重复竞态用例至少 20 次，报告成功次数和不稳定情况。禁止在测试里加全局锁掩盖竞态。

优先用仓库现有 unittest 和 HTTPX 风格。用独立 Python 3.12 虚拟环境安装 backend/requirements.txt，执行目标测试和 python -m unittest discover -s backend/tests -v。检查实际发现的测试数量，不能通过删测试、放宽断言或静默跳过来变绿。新增测试先证明关键断言能发现错误。若暴露现有业务缺陷，保留复现证据并标明阻塞，不擅自更改产品规则。

检查 git diff --check、暂存区和 git status。只按明确文件路径 git add，禁止 git add . 或 -A。验证通过后做一个本地 commit，保留分支与 worktree，不合并、不 push、不开 PR、不部署。权限或依赖阻塞时保留成果并说明，不伪造通过或提交。最终列出基线 SHA、分支、worktree、提交 SHA、改动文件、实跑命令、通过/失败/跳过数和遗留问题；如无改动，不创建空提交。 建议提交信息为 test(redemption): 兑换码边界和并发兑换。
```

## 05 · 部署脚本故障与退出码（P0）

```text
你的任务是直接实现并验证下面这一项，完成本地 Git 提交。项目是个人树莓派 Pi Portal。主仓库为 $HOME/Documents/WebApp/Pi/portal，不是上层 WebApp。技术栈为 FastAPI、SQLAlchemy、SQLite WAL、原生 JS、systemd 和 GitHub Actions。先读适用的 AGENTS.md、README、docs/ci-plan.md 和相关实现，核对实际接口。

只负责「05 部署脚本故障与退出码」。分支 ci/deploy-tests，独立目录 $HOME/Documents/WebApp/Pi/ci-worktrees/deploy-tests。先核对 git status -sb、git branch 和 git worktree list。确认本地 ci/base 已含 .github/workflows/ci.yml、scripts/pipeline_notify.py 和 docs/ci-plan.md，再执行 git worktree add -b ci/deploy-tests $HOME/Documents/WebApp/Pi/ci-worktrees/deploy-tests ci/base。若缺基线则明确报告依赖，不能改用 main 或远端旧代码。同名分支已存在时只在确认属于本任务且干净的原 worktree 续做，禁止覆盖。

主工作区可能有其他人正在写的微信归档和 README。保留全部现有改动，不切换主工作区分支、不 stash、不 reset、不 clean、不改别人的文件。只在自己的 worktree 安装依赖和测试。禁止连接生产 Pi、运行真实部署、访问真实数据库或聊天记录、读取真实 .env 或 keys、发送通知、上传产物。用临时数据、假凭据和外部服务替身。注意导入 backend.app.main 就会建表，导入前隔离配置、文件、调度器和网络。

只新增 backend/tests/test_update_pi_script.py。把 scripts/update_pi.sh 复制到完全隔离的临时伪仓库，预先放置 git、sudo、systemctl、python、pip 和虚拟环境替身，保证任何分支都不会调用真实提权、安装或重启。用 subprocess 执行脚本，记录参数和调用顺序。覆盖拉取、安装、迁移、重启、状态和健康检查逐步失败，成功、Bark 超时、缺密钥。验证失败即停、仅尝试一次通知、阶段准确、退出码不被覆盖。用假 HTTP 响应测试内嵌健康检查的错误 JSON、错误结构、重试后成功、持续失败，不能只把整段 Python 模拟为成功。

优先用仓库现有 unittest 和 HTTPX 风格。用独立 Python 3.12 虚拟环境安装 backend/requirements.txt，执行目标测试和 python -m unittest discover -s backend/tests -v。检查实际发现的测试数量，不能通过删测试、放宽断言或静默跳过来变绿。新增测试先证明关键断言能发现错误。若暴露现有业务缺陷，保留复现证据并标明阻塞，不擅自更改产品规则。

检查 git diff --check、暂存区和 git status。只按明确文件路径 git add，禁止 git add . 或 -A。验证通过后做一个本地 commit，保留分支与 worktree，不合并、不 push、不开 PR、不部署。权限或依赖阻塞时保留成果并说明，不伪造通过或提交。最终列出基线 SHA、分支、worktree、提交 SHA、改动文件、实跑命令、通过/失败/跳过数和遗留问题；如无改动，不创建空提交。 建议提交信息为 test(deploy-tests): 部署脚本故障与退出码。
```

## 06 · Bark、WxBot 与通知回退（P1）

```text
你的任务是直接实现并验证下面这一项，完成本地 Git 提交。项目是个人树莓派 Pi Portal。主仓库为 $HOME/Documents/WebApp/Pi/portal，不是上层 WebApp。技术栈为 FastAPI、SQLAlchemy、SQLite WAL、原生 JS、systemd 和 GitHub Actions。先读适用的 AGENTS.md、README、docs/ci-plan.md 和相关实现，核对实际接口。

只负责「06 Bark、WxBot 与通知回退」。分支 ci/notify-regression，独立目录 $HOME/Documents/WebApp/Pi/ci-worktrees/notify-regression。先核对 git status -sb、git branch 和 git worktree list。确认本地 ci/base 已含 .github/workflows/ci.yml、scripts/pipeline_notify.py 和 docs/ci-plan.md，再执行 git worktree add -b ci/notify-regression $HOME/Documents/WebApp/Pi/ci-worktrees/notify-regression ci/base。若缺基线则明确报告依赖，不能改用 main 或远端旧代码。同名分支已存在时只在确认属于本任务且干净的原 worktree 续做，禁止覆盖。

主工作区可能有其他人正在写的微信归档和 README。保留全部现有改动，不切换主工作区分支、不 stash、不 reset、不 clean、不改别人的文件。只在自己的 worktree 安装依赖和测试。禁止连接生产 Pi、运行真实部署、访问真实数据库或聊天记录、读取真实 .env 或 keys、发送通知、上传产物。用临时数据、假凭据和外部服务替身。注意导入 backend.app.main 就会建表，导入前隔离配置、文件、调度器和网络。

只新增 backend/tests/test_notify_regressions.py。先盘点 test_notify.py、test_wxbot.py、test_tasks.py 和 test_pipeline_notify.py，补缺口，避免重复。用 MockTransport 和假时间模拟多通道部分成功、超时、业务拒绝、冷却窗口边界、重启后去重、WxBot 202 已受理不重复回退、应回退时仅发送预期次数。区分通知中枢、定时任务与 CI 独立 Bark 三条路径。断言投递次数、返回状态、日志和异常输出不包含模拟密钥。全程离线。

优先用仓库现有 unittest 和 HTTPX 风格。用独立 Python 3.12 虚拟环境安装 backend/requirements.txt，执行目标测试和 python -m unittest discover -s backend/tests -v。检查实际发现的测试数量，不能通过删测试、放宽断言或静默跳过来变绿。新增测试先证明关键断言能发现错误。若暴露现有业务缺陷，保留复现证据并标明阻塞，不擅自更改产品规则。

检查 git diff --check、暂存区和 git status。只按明确文件路径 git add，禁止 git add . 或 -A。验证通过后做一个本地 commit，保留分支与 worktree，不合并、不 push、不开 PR、不部署。权限或依赖阻塞时保留成果并说明，不伪造通过或提交。最终列出基线 SHA、分支、worktree、提交 SHA、改动文件、实跑命令、通过/失败/跳过数和遗留问题；如无改动，不创建空提交。 建议提交信息为 test(notify-regression): Bark、WxBot 与通知回退。
```

## 07 · 定时任务恢复和悉尼夏令时（P1）

```text
你的任务是直接实现并验证下面这一项，完成本地 Git 提交。项目是个人树莓派 Pi Portal。主仓库为 $HOME/Documents/WebApp/Pi/portal，不是上层 WebApp。技术栈为 FastAPI、SQLAlchemy、SQLite WAL、原生 JS、systemd 和 GitHub Actions。先读适用的 AGENTS.md、README、docs/ci-plan.md 和相关实现，核对实际接口。

只负责「07 定时任务恢复和悉尼夏令时」。分支 ci/scheduler，独立目录 $HOME/Documents/WebApp/Pi/ci-worktrees/scheduler。先核对 git status -sb、git branch 和 git worktree list。确认本地 ci/base 已含 .github/workflows/ci.yml、scripts/pipeline_notify.py 和 docs/ci-plan.md，再执行 git worktree add -b ci/scheduler $HOME/Documents/WebApp/Pi/ci-worktrees/scheduler ci/base。若缺基线则明确报告依赖，不能改用 main 或远端旧代码。同名分支已存在时只在确认属于本任务且干净的原 worktree 续做，禁止覆盖。

主工作区可能有其他人正在写的微信归档和 README。保留全部现有改动，不切换主工作区分支、不 stash、不 reset、不 clean、不改别人的文件。只在自己的 worktree 安装依赖和测试。禁止连接生产 Pi、运行真实部署、访问真实数据库或聊天记录、读取真实 .env 或 keys、发送通知、上传产物。用临时数据、假凭据和外部服务替身。注意导入 backend.app.main 就会建表，导入前隔离配置、文件、调度器和网络。

只新增 backend/tests/test_scheduler_time.py。检查 services 下的调度器、tasks 路由和已有测试。覆盖创建、修改、禁用、删除、重启恢复、重复注册以及 America 以外的实际项目时区 Australia/Sydney。用确定性时钟测试普通日期、春季不存在的本地时间、秋季重复的时间和跨日。先确认调度库和项目已定义的规则，用 UTC 时间及投递次数验证。未定义的策略明确列为待决，不自行改变业务语义。模拟所有通知、外部调用和 systemd，退出后清理后台任务。

优先用仓库现有 unittest 和 HTTPX 风格。用独立 Python 3.12 虚拟环境安装 backend/requirements.txt，执行目标测试和 python -m unittest discover -s backend/tests -v。检查实际发现的测试数量，不能通过删测试、放宽断言或静默跳过来变绿。新增测试先证明关键断言能发现错误。若暴露现有业务缺陷，保留复现证据并标明阻塞，不擅自更改产品规则。

检查 git diff --check、暂存区和 git status。只按明确文件路径 git add，禁止 git add . 或 -A。验证通过后做一个本地 commit，保留分支与 worktree，不合并、不 push、不开 PR、不部署。权限或依赖阻塞时保留成果并说明，不伪造通过或提交。最终列出基线 SHA、分支、worktree、提交 SHA、改动文件、实跑命令、通过/失败/跳过数和遗留问题；如无改动，不创建空提交。 建议提交信息为 test(scheduler): 定时任务恢复和悉尼夏令时。
```

## 08 · myPlan watcher 离线回归（P1）

```text
你的任务是直接实现并验证下面这一项，完成本地 Git 提交。项目是个人树莓派 Pi Portal。主仓库为 $HOME/Documents/WebApp/Pi/portal，不是上层 WebApp。技术栈为 FastAPI、SQLAlchemy、SQLite WAL、原生 JS、systemd 和 GitHub Actions。先读适用的 AGENTS.md、README、docs/ci-plan.md 和相关实现，核对实际接口。

只负责「08 myPlan watcher 离线回归」。分支 ci/watcher，独立目录 $HOME/Documents/WebApp/Pi/ci-worktrees/watcher。先核对 git status -sb、git branch 和 git worktree list。确认本地 ci/base 已含 .github/workflows/ci.yml、scripts/pipeline_notify.py 和 docs/ci-plan.md，再执行 git worktree add -b ci/watcher $HOME/Documents/WebApp/Pi/ci-worktrees/watcher ci/base。若缺基线则明确报告依赖，不能改用 main 或远端旧代码。同名分支已存在时只在确认属于本任务且干净的原 worktree 续做，禁止覆盖。

主工作区可能有其他人正在写的微信归档和 README。保留全部现有改动，不切换主工作区分支、不 stash、不 reset、不 clean、不改别人的文件。只在自己的 worktree 安装依赖和测试。禁止连接生产 Pi、运行真实部署、访问真实数据库或聊天记录、读取真实 .env 或 keys、发送通知、上传产物。用临时数据、假凭据和外部服务替身。注意导入 backend.app.main 就会建表，导入前隔离配置、文件、调度器和网络。

范围限 scripts/myplan_watcher/tests/ 和新的 scripts/myplan_watcher/TESTING.md。阅读 requirements.txt、cadence、watcher、state、extractor、notify 和现有测试。用合成响应覆盖首次读取、相同结果不重复推送、分数变动、登录失效、字段缺失、请求超时、状态恢复、文件锁和退避。不要登录学校系统、读取真实浏览器或启动真实定时服务。额外安装该模块的 requirements.txt，运行 python -m unittest discover -s scripts/myplan_watcher/tests -v。写明 Linux CI 依赖、运行命令与触发路径，交由集成 agent 接工作流。

优先用仓库现有 unittest 和 HTTPX 风格。用独立 Python 3.12 虚拟环境安装 backend/requirements.txt，执行目标测试和 python -m unittest discover -s backend/tests -v。检查实际发现的测试数量，不能通过删测试、放宽断言或静默跳过来变绿。新增测试先证明关键断言能发现错误。若暴露现有业务缺陷，保留复现证据并标明阻塞，不擅自更改产品规则。

检查 git diff --check、暂存区和 git status。只按明确文件路径 git add，禁止 git add . 或 -A。验证通过后做一个本地 commit，保留分支与 worktree，不合并、不 push、不开 PR、不部署。权限或依赖阻塞时保留成果并说明，不伪造通过或提交。最终列出基线 SHA、分支、worktree、提交 SHA、改动文件、实跑命令、通过/失败/跳过数和遗留问题；如无改动，不创建空提交。 建议提交信息为 test(watcher): myPlan watcher 离线回归。
```

## 09 · 微信归档分页与检索（P1）

```text
你的任务是直接实现并验证下面这一项，完成本地 Git 提交。项目是个人树莓派 Pi Portal。主仓库为 $HOME/Documents/WebApp/Pi/portal，不是上层 WebApp。技术栈为 FastAPI、SQLAlchemy、SQLite WAL、原生 JS、systemd 和 GitHub Actions。先读适用的 AGENTS.md、README、docs/ci-plan.md 和相关实现，核对实际接口。

只负责「09 微信归档分页与检索」。分支 ci/wechat-search，独立目录 $HOME/Documents/WebApp/Pi/ci-worktrees/wechat-search。先核对 git status -sb、git branch 和 git worktree list。确认本地 ci/base 已含 .github/workflows/ci.yml、scripts/pipeline_notify.py 和 docs/ci-plan.md，再执行 git worktree add -b ci/wechat-search $HOME/Documents/WebApp/Pi/ci-worktrees/wechat-search ci/base。若缺基线则明确报告依赖，不能改用 main 或远端旧代码。同名分支已存在时只在确认属于本任务且干净的原 worktree 续做，禁止覆盖。

主工作区可能有其他人正在写的微信归档和 README。保留全部现有改动，不切换主工作区分支、不 stash、不 reset、不 clean、不改别人的文件。只在自己的 worktree 安装依赖和测试。禁止连接生产 Pi、运行真实部署、访问真实数据库或聊天记录、读取真实 .env 或 keys、发送通知、上传产物。用临时数据、假凭据和外部服务替身。注意导入 backend.app.main 就会建表，导入前隔离配置、文件、调度器和网络。

前置条件是本地 ci/base 已包含正式提交的微信归档模块。若未包含，停止并说明缺失的前置提交，不能复制正在开发的文件。只新增 backend/tests/test_wechat_search_regression.py。阅读 test_wechat_archive.py 和 wechat_archive/router.py，构造小型临时 SQLite 与合成中文消息。覆盖同秒多条、稳定排序、连续多页无漏无重、空页、中文检索、标点、短关键词、聊天范围与上下文定位、媒体缺失。以手工期望 ID 序列验证。大规模性能测试留给独立任务。

优先用仓库现有 unittest 和 HTTPX 风格。用独立 Python 3.12 虚拟环境安装 backend/requirements.txt，执行目标测试和 python -m unittest discover -s backend/tests -v。检查实际发现的测试数量，不能通过删测试、放宽断言或静默跳过来变绿。新增测试先证明关键断言能发现错误。若暴露现有业务缺陷，保留复现证据并标明阻塞，不擅自更改产品规则。

检查 git diff --check、暂存区和 git status。只按明确文件路径 git add，禁止 git add . 或 -A。验证通过后做一个本地 commit，保留分支与 worktree，不合并、不 push、不开 PR、不部署。权限或依赖阻塞时保留成果并说明，不伪造通过或提交。最终列出基线 SHA、分支、worktree、提交 SHA、改动文件、实跑命令、通过/失败/跳过数和遗留问题；如无改动，不创建空提交。 建议提交信息为 test(wechat-search): 微信归档分页与检索。
```

## 10 · 微信归档授权、分享与媒体（P1）

```text
你的任务是直接实现并验证下面这一项，完成本地 Git 提交。项目是个人树莓派 Pi Portal。主仓库为 $HOME/Documents/WebApp/Pi/portal，不是上层 WebApp。技术栈为 FastAPI、SQLAlchemy、SQLite WAL、原生 JS、systemd 和 GitHub Actions。先读适用的 AGENTS.md、README、docs/ci-plan.md 和相关实现，核对实际接口。

只负责「10 微信归档授权、分享与媒体」。分支 ci/wechat-access，独立目录 $HOME/Documents/WebApp/Pi/ci-worktrees/wechat-access。先核对 git status -sb、git branch 和 git worktree list。确认本地 ci/base 已含 .github/workflows/ci.yml、scripts/pipeline_notify.py 和 docs/ci-plan.md，再执行 git worktree add -b ci/wechat-access $HOME/Documents/WebApp/Pi/ci-worktrees/wechat-access ci/base。若缺基线则明确报告依赖，不能改用 main 或远端旧代码。同名分支已存在时只在确认属于本任务且干净的原 worktree 续做，禁止覆盖。

主工作区可能有其他人正在写的微信归档和 README。保留全部现有改动，不切换主工作区分支、不 stash、不 reset、不 clean、不改别人的文件。只在自己的 worktree 安装依赖和测试。禁止连接生产 Pi、运行真实部署、访问真实数据库或聊天记录、读取真实 .env 或 keys、发送通知、上传产物。用临时数据、假凭据和外部服务替身。注意导入 backend.app.main 就会建表，导入前隔离配置、文件、调度器和网络。

前置条件是本地 ci/base 已包含正式提交的微信归档模块。若缺失，停止并报告，不复制其他 agent 的开发文件。只新增 backend/tests/test_wechat_access_regression.py。对照路由和测试，用两个虚构聊天和临时媒体目录，覆盖未授权、仅有分级权限、指定应用授权、管理员、有效分享和撤销分享。测试分享只返回已选消息和允许的媒体，其他会话、未分享内容、过期或撤销后的资源均不可见。按真实接口检查媒体目录边界与缺失文件行为。所有内容均用本地假数据。

优先用仓库现有 unittest 和 HTTPX 风格。用独立 Python 3.12 虚拟环境安装 backend/requirements.txt，执行目标测试和 python -m unittest discover -s backend/tests -v。检查实际发现的测试数量，不能通过删测试、放宽断言或静默跳过来变绿。新增测试先证明关键断言能发现错误。若暴露现有业务缺陷，保留复现证据并标明阻塞，不擅自更改产品规则。

检查 git diff --check、暂存区和 git status。只按明确文件路径 git add，禁止 git add . 或 -A。验证通过后做一个本地 commit，保留分支与 worktree，不合并、不 push、不开 PR、不部署。权限或依赖阻塞时保留成果并说明，不伪造通过或提交。最终列出基线 SHA、分支、worktree、提交 SHA、改动文件、实跑命令、通过/失败/跳过数和遗留问题；如无改动，不创建空提交。 建议提交信息为 test(wechat-access): 微信归档授权、分享与媒体。
```

## 11 · 桌面和移动端浏览器测试（P1）

```text
你的任务是直接实现并验证下面这一项，完成本地 Git 提交。项目是个人树莓派 Pi Portal。主仓库为 $HOME/Documents/WebApp/Pi/portal，不是上层 WebApp。技术栈为 FastAPI、SQLAlchemy、SQLite WAL、原生 JS、systemd 和 GitHub Actions。先读适用的 AGENTS.md、README、docs/ci-plan.md 和相关实现，核对实际接口。

只负责「11 桌面和移动端浏览器测试」。分支 ci/browser，独立目录 $HOME/Documents/WebApp/Pi/ci-worktrees/browser。先核对 git status -sb、git branch 和 git worktree list。确认本地 ci/base 已含 .github/workflows/ci.yml、scripts/pipeline_notify.py 和 docs/ci-plan.md，再执行 git worktree add -b ci/browser $HOME/Documents/WebApp/Pi/ci-worktrees/browser ci/base。若缺基线则明确报告依赖，不能改用 main 或远端旧代码。同名分支已存在时只在确认属于本任务且干净的原 worktree 续做，禁止覆盖。

主工作区可能有其他人正在写的微信归档和 README。保留全部现有改动，不切换主工作区分支、不 stash、不 reset、不 clean、不改别人的文件。只在自己的 worktree 安装依赖和测试。禁止连接生产 Pi、运行真实部署、访问真实数据库或聊天记录、读取真实 .env 或 keys、发送通知、上传产物。用临时数据、假凭据和外部服务替身。注意导入 backend.app.main 就会建表，导入前隔离配置、文件、调度器和网络。

只在 tests/e2e/ 下新增独立 Playwright Python 测试、requirements.txt 和 README.md，明确提供 python -m unittest discover -s tests/e2e -v 入口。自动拉起隔离的临时 Portal，仅监听 loopback 随机端口，阻止浏览器和服务对外请求。用合成账号完成登录、兑换、打开应用、刷新、退出、再次访问受限页面。覆盖 393×852、820×1180、1512×982、1920×1080，检查关键控件可操作、无意外横向溢出和未捕获 JS 异常。使用可靠选择器与条件等待。失败时只把合成页面截图写入临时目录，禁止保留 cookie 或登录状态。安装 Chromium 并实跑，记录每个视口结果和 CI 命令。

优先用仓库现有 unittest 和 HTTPX 风格。用独立 Python 3.12 虚拟环境安装 backend/requirements.txt，执行目标测试和 python -m unittest discover -s backend/tests -v。检查实际发现的测试数量，不能通过删测试、放宽断言或静默跳过来变绿。新增测试先证明关键断言能发现错误。若暴露现有业务缺陷，保留复现证据并标明阻塞，不擅自更改产品规则。

检查 git diff --check、暂存区和 git status。只按明确文件路径 git add，禁止 git add . 或 -A。验证通过后做一个本地 commit，保留分支与 worktree，不合并、不 push、不开 PR、不部署。权限或依赖阻塞时保留成果并说明，不伪造通过或提交。最终列出基线 SHA、分支、worktree、提交 SHA、改动文件、实跑命令、通过/失败/跳过数和遗留问题；如无改动，不创建空提交。 建议提交信息为 test(browser): 桌面和移动端浏览器测试。
```

## 12 · 十万条聊天记录性能基准（P2）

```text
你的任务是直接实现并验证下面这一项，完成本地 Git 提交。项目是个人树莓派 Pi Portal。主仓库为 $HOME/Documents/WebApp/Pi/portal，不是上层 WebApp。技术栈为 FastAPI、SQLAlchemy、SQLite WAL、原生 JS、systemd 和 GitHub Actions。先读适用的 AGENTS.md、README、docs/ci-plan.md 和相关实现，核对实际接口。

只负责「12 十万条聊天记录性能基准」。分支 ci/performance，独立目录 $HOME/Documents/WebApp/Pi/ci-worktrees/performance。先核对 git status -sb、git branch 和 git worktree list。确认本地 ci/base 已含 .github/workflows/ci.yml、scripts/pipeline_notify.py 和 docs/ci-plan.md，再执行 git worktree add -b ci/performance $HOME/Documents/WebApp/Pi/ci-worktrees/performance ci/base。若缺基线则明确报告依赖，不能改用 main 或远端旧代码。同名分支已存在时只在确认属于本任务且干净的原 worktree 续做，禁止覆盖。

主工作区可能有其他人正在写的微信归档和 README。保留全部现有改动，不切换主工作区分支、不 stash、不 reset、不 clean、不改别人的文件。只在自己的 worktree 安装依赖和测试。禁止连接生产 Pi、运行真实部署、访问真实数据库或聊天记录、读取真实 .env 或 keys、发送通知、上传产物。用临时数据、假凭据和外部服务替身。注意导入 backend.app.main 就会建表，导入前隔离配置、文件、调度器和网络。

本地 ci/base 必须已有已提交的微信归档模块，否则停止并报告。只新增 tests/performance/ 下的 benchmark.py、README.md 和必要辅助模块。入口 python tests/performance/benchmark.py --messages 100000。以固定随机种子生成临时库，包含同秒消息和不同频率的中文关键词，不生成大媒体。测量真实首页接口、应用列表、归档首屏、深分页和全文检索，验证结果正确后分别预热和采样至少 30 次。输出 JSON 格式的样本数、中位数、P95、环境、SQLite 版本和查询计划。支持同环境可选基线，P95 退化超过 30% 只告警。禁止把本机结果当成 Pi 实测，不提交数据或跑分产物。

优先用仓库现有 unittest 和 HTTPX 风格。用独立 Python 3.12 虚拟环境安装 backend/requirements.txt，执行目标测试和 python -m unittest discover -s backend/tests -v。检查实际发现的测试数量，不能通过删测试、放宽断言或静默跳过来变绿。新增测试先证明关键断言能发现错误。若暴露现有业务缺陷，保留复现证据并标明阻塞，不擅自更改产品规则。

检查 git diff --check、暂存区和 git status。只按明确文件路径 git add，禁止 git add . 或 -A。验证通过后做一个本地 commit，保留分支与 worktree，不合并、不 push、不开 PR、不部署。权限或依赖阻塞时保留成果并说明，不伪造通过或提交。最终列出基线 SHA、分支、worktree、提交 SHA、改动文件、实跑命令、通过/失败/跳过数和遗留问题；如无改动，不创建空提交。 建议提交信息为 test(performance): 十万条聊天记录性能基准。
```

## 13 · SQLite 备份和恢复演练（P2）

```text
你的任务是直接实现并验证下面这一项，完成本地 Git 提交。项目是个人树莓派 Pi Portal。主仓库为 $HOME/Documents/WebApp/Pi/portal，不是上层 WebApp。技术栈为 FastAPI、SQLAlchemy、SQLite WAL、原生 JS、systemd 和 GitHub Actions。先读适用的 AGENTS.md、README、docs/ci-plan.md 和相关实现，核对实际接口。

只负责「13 SQLite 备份和恢复演练」。分支 ci/recovery，独立目录 $HOME/Documents/WebApp/Pi/ci-worktrees/recovery。先核对 git status -sb、git branch 和 git worktree list。确认本地 ci/base 已含 .github/workflows/ci.yml、scripts/pipeline_notify.py 和 docs/ci-plan.md，再执行 git worktree add -b ci/recovery $HOME/Documents/WebApp/Pi/ci-worktrees/recovery ci/base。若缺基线则明确报告依赖，不能改用 main 或远端旧代码。同名分支已存在时只在确认属于本任务且干净的原 worktree 续做，禁止覆盖。

主工作区可能有其他人正在写的微信归档和 README。保留全部现有改动，不切换主工作区分支、不 stash、不 reset、不 clean、不改别人的文件。只在自己的 worktree 安装依赖和测试。禁止连接生产 Pi、运行真实部署、访问真实数据库或聊天记录、读取真实 .env 或 keys、发送通知、上传产物。用临时数据、假凭据和外部服务替身。注意导入 backend.app.main 就会建表，导入前隔离配置、文件、调度器和网络。

只新增 tests/recovery/ 下的离线演练脚本、unittest 用例和 README.md，提供 python -m unittest discover -s tests/recovery -v 入口。模拟带 WAL 且有未 checkpoint 的已提交数据、备份过程中有读写、新版本启动失败、备份损坏和恢复到独立临时路径。使用 SQLite 在线备份 API，验证一致性、外键、账号、权限、任务、日志及媒体目录保持原样。恢复失败时不覆盖源库，明确模拟回退与真实旧版本启动验证的区别。禁止触碰真实 data、媒体、systemd 或修改生产更新脚本。

优先用仓库现有 unittest 和 HTTPX 风格。用独立 Python 3.12 虚拟环境安装 backend/requirements.txt，执行目标测试和 python -m unittest discover -s backend/tests -v。检查实际发现的测试数量，不能通过删测试、放宽断言或静默跳过来变绿。新增测试先证明关键断言能发现错误。若暴露现有业务缺陷，保留复现证据并标明阻塞，不擅自更改产品规则。

检查 git diff --check、暂存区和 git status。只按明确文件路径 git add，禁止 git add . 或 -A。验证通过后做一个本地 commit，保留分支与 worktree，不合并、不 push、不开 PR、不部署。权限或依赖阻塞时保留成果并说明，不伪造通过或提交。最终列出基线 SHA、分支、worktree、提交 SHA、改动文件、实跑命令、通过/失败/跳过数和遗留问题；如无改动，不创建空提交。 建议提交信息为 test(recovery): SQLite 备份和恢复演练。
```

## 90 · 汇总分支并接入 GitHub Actions（收尾）

```text
你的任务是直接实现并验证下面这一项，完成本地 Git 提交。项目是个人树莓派 Pi Portal。主仓库为 $HOME/Documents/WebApp/Pi/portal，不是上层 WebApp。技术栈为 FastAPI、SQLAlchemy、SQLite WAL、原生 JS、systemd 和 GitHub Actions。先读适用的 AGENTS.md、README、docs/ci-plan.md 和相关实现，核对实际接口。

只负责「90 汇总分支并接入 GitHub Actions」。分支 ci/integration，独立目录 $HOME/Documents/WebApp/Pi/ci-worktrees/integration。先核对 git status -sb、git branch 和 git worktree list。确认本地 ci/base 已含 .github/workflows/ci.yml、scripts/pipeline_notify.py 和 docs/ci-plan.md，再执行 git worktree add -b ci/integration $HOME/Documents/WebApp/Pi/ci-worktrees/integration ci/base。若缺基线则明确报告依赖，不能改用 main 或远端旧代码。同名分支已存在时只在确认属于本任务且干净的原 worktree 续做，禁止覆盖。

主工作区可能有其他人正在写的微信归档和 README。保留全部现有改动，不切换主工作区分支、不 stash、不 reset、不 clean、不改别人的文件。只在自己的 worktree 安装依赖和测试。禁止连接生产 Pi、运行真实部署、访问真实数据库或聊天记录、读取真实 .env 或 keys、发送通知、上传产物。用临时数据、假凭据和外部服务替身。注意导入 backend.app.main 就会建表，导入前隔离配置、文件、调度器和网络。

创建本地 ci/integration，基于 ci/base。只集成本地确实存在、相对基线有新提交且审查通过的下列分支。逐个核对 git log 和 diff，列出缺失、阻塞和已纳入的分支。若 ci/integration 已存在，在其专属干净 worktree 续做，不重置。用非破坏性 merge 逐个纳入，遇冲突保留双方语义，禁止替其他 agent 提交未完成的工作。不要顺带合并主工作区的微信或 README。
允许集成的分支为 ci/startup, ci/migrations, ci/permissions, ci/redemption, ci/deploy-tests, ci/notify-regression, ci/scheduler, ci/watcher, ci/wechat-search, ci/wechat-access, ci/browser, ci/performance, ci/recovery
只在本次集成中维护 .github/workflows/ 和 docs/ci-plan.md。保留基础 checks 与 main 单次 Bark 通知，接入实际已有的任务。backend/tests 由 unittest 自动发现。watcher 和浏览器按相关变更或手动触发，公共数据库、鉴权、依赖与工作流变化也要覆盖。重型性能和恢复按手动或夜间运行，不让尚未合入的目录造成失败。PR 不读取 Bark 密钥，避免 pull_request_target 执行 PR 代码。通知区分失败、取消、合理跳过，不得把必需检查失败报成成功。不要重复通知。逐项跑对应命令，校验 YAML、shell 与触发条件，能用 actionlint 时也运行。报告实际测试范围、未验证的 GitHub 行为和最终 SHA。

优先用仓库现有 unittest 和 HTTPX 风格。用独立 Python 3.12 虚拟环境安装 backend/requirements.txt，执行目标测试和 python -m unittest discover -s backend/tests -v。检查实际发现的测试数量，不能通过删测试、放宽断言或静默跳过来变绿。新增测试先证明关键断言能发现错误。若暴露现有业务缺陷，保留复现证据并标明阻塞，不擅自更改产品规则。

检查 git diff --check、暂存区和 git status。只按明确文件路径 git add，禁止 git add . 或 -A。验证通过后做一个本地 commit，保留分支与 worktree，仅允许上述本地集成、不 push、不开 PR、不部署。权限或依赖阻塞时保留成果并说明，不伪造通过或提交。最终列出基线 SHA、分支、worktree、提交 SHA、改动文件、实跑命令、通过/失败/跳过数和遗留问题；如无改动，不创建空提交。 建议提交信息为 ci(integration): 汇总分支并接入 GitHub Actions。
```

## 91 · 仅推送集成分支（可选发布）

```text
本条明确授权推送一个 GitHub 分支。仓库 $HOME/Documents/WebApp/Pi/portal 是个人树莓派 Pi Portal，FastAPI、SQLite 和 GitHub Actions。先读适用的 AGENTS.md、docs/ci-plan.md、工作流及 git worktree list。只在 ci/integration 所在的干净 worktree 工作，禁止改动主工作区、stash、reset、clean 或提交其他人的文件。
确认 origin 是该项目原有远端，fetch 后检查 origin/main...ci/integration 的提交与完整 diff，列出将发布的功能和缺失模块。确认包含预期本地集成提交，无真实凭据、数据库、媒体或无关改动，检查远端 main 是否有未纳入的新提交。核对是否有其他工作流会因分支 push 启动生产部署，有则停止。运行工作流等价的基础检查、离线测试和已合入的相关扩展测试。不得使用真实服务、生产数据或手机通知。
检查通过且无意外差异时，仅执行 git push -u origin refs/heads/ci/integration:refs/heads/ci/integration。禁止 force push、推 main、创建 PR、修改仓库设置或密钥、部署树莓派。用 git ls-remote 核对远端 SHA 与本地一致。若失败，保留本地提交并报告具体阻塞。回报测试结果、推送 SHA、分支链接及是否实际触发工作流。当前基础工作流只监听 main push、对 main 的 PR 和手动运行，分支 push 后可能不会有 CI 记录，不能据此声称 CI 通过。
```
