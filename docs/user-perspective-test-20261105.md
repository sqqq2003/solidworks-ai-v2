# 用户视角全流程测试与修复计划书（2026-11-05）

## 0. 证据边界（先读）

本次全部结论来自 **Windows 离线 / 模拟执行**：假 COM、假进程探针、纯几何导入检查、合成 DXF。
**没有 SolidWorks 实机通过，没有机械工程验收。** 凡涉及原生写入的路径（`action=generate` + `--sw-exe`）本次一律未执行，只验证了它的拒绝门槛。
实机结论仍只来自本机 Grok Bot 证据，并由 Codex 另轨复核。

测试环境：

| 项 | 值 |
|---|---|
| 分支 / 修订 | `dev/cloud-ai` @ `546547a` |
| 平台 | Windows 10.0.26200，控制台代码页 936（GBK） |
| Python | 3.14.7（`C:\Users\yue\miniconda3\python.exe`） |
| 依赖 | ezdxf 可用、tkinter 9.0 可用、pywin32 可用 |
| 工作目录 | 会话独立副本，未触碰用户 D 盘程序与客户 CAD |

## 1. 已走通的用户路径（逐项从头到尾）

| # | 用户动作 | 命令 | 结果 |
|---|---|---|---|
| 1 | 环境自检 | `python work/project.py doctor` | 通过，exit 0，输出 JSON |
| 2 | 项目能力总览 | `python work/project.py status` | 通过，10 个模块状态如实显示 |
| 3 | 离线测试基线 | `python work/run_cloud_tests.py` | **775 ran / 769 passed / 0 failures / 0 errors / 6 skipped**，跨进程锁通过 |
| 4 | 整机冒烟 | `python examples/project_smoke.py` | 通过，analyzed 1 / planned 2 / review_required 2 |
| 5 | 批量串行任务 | `python work/project.py batch runtime/whole-project-smoke/jobs.json` | 通过，exit 3（pending，符合文档语义） |
| 6 | QL 规划 | `python work/project.py ql --action plan --config examples/ql5050px_unified_config.json` | 通过，exit 3 = `pending_mapping` |
| 7 | QL 流水线 | `... ql --action pipeline ...` | 通过，completed 5 / failed 0 / pending_native 1 |
| 8 | 整机参数预检 | `python -X utf8 -m src.a01_parametric.cli --length 1800 --width 900 --height 1500` | 通过，12 项真实 OEM 值保持 `pending_mapping`，未冒充完成 |
| 9 | 滚筒识别 | `python src/sw_tool_cli.py --mode roller --input <合成DXF> --analyze-only` | 通过，识别出 1000×50×12 无动力滚筒，`geometry_inferred=false` |
| 10 | 钣金规划 | `... --mode sheet --plan-only` | 出计划，但见 **缺陷 D1** |
| 11 | 车件规划 | `... --mode turned --plan-only` | 通过，旋转轮廓 120×16，`threads=cosmetic_or_pending_not_certified` |
| 12 | 桌面工作台 | `python app.py` | 通过，GUI 常驻无异常；84 个控件；5 种模式切换、8 个面板动作全部 OK |
| 13 | MCP stdio | `python work/ai_gateway.py --workspace <dir>` | 通过，`initialize`/`tools/list`/`tools/call` 握手正常，3 个工具 |
| 14 | MCP 安全门槛 | generate / 未知工具 / 路径穿越 | 全部正确拒绝：`native generation disabled`、`unknown tool`、`path escapes configured workspace` |
| 15 | HTTP 工具接口 | `--transport http --port 8791` + Bearer | 通过，无令牌 401、错令牌 401、未知路由 404、坏 body 400、多余顶层键 400 |
| 16 | 源码测试包 | `prepare_test_handoff.py` → `verify_test_handoff.py` | **文档流程断裂**，见 **缺陷 D2**；手工解压后 verify = `verified` |

**总体判断：** 核心离线链路和 AI 客户端接口是健康的，安全门槛（原生生成需主机 `--sw-exe` + `confirmed`、路径沙箱、单执行锁、确认摘要绑定源文件哈希）设计扎实且实测有效。问题集中在 **参数来源标注的真实性**、**文档化流程的可用性** 和 **Windows 中文控制台输出** 三处。

## 2. 缺陷清单

### D1 —【高】钣金 CLI 用默认值冒充"操作员显式输入"

**现象**：不提供任何参数运行

```bash
python src/sw_tool_cli.py --mode sheet --input runtime/whole-project-smoke/synthetic-plate.dxf --plan-only
```

输出的计划里：

```json
"parameters": {"thickness_mm": 1.2, "radius_mm": 1.2, "angle_degrees": 90.0, "k_factor": null},
"parameter_source": "explicit_operator_inputs",
"pending": ["k_factor"]
```

操作员什么都没填，板厚 1.2 / 半径 1.2 / 角度 90 却被悄悄顶替，并且 **被标注为"操作员显式输入"**。只有 `k_factor` 进了 `pending`。

**根因**：
- `src/sw_tool_cli.py:65-67` — `--thickness default=1.2`、`--radius default=1.2`、`--angle default=90.0`
- `src/sheet_metal_pipeline.py:120` — 无条件写死 `'parameter_source': 'explicit_operator_inputs'`

**为什么严重**：这直接违反项目自己记录的用户纠正（`app.py:63`）：

> t/R/angle/K 故意留空：每单必须由操作员显式填写，不许用上次的数或通用值悄悄顶替（2026-10-24 用户纠正）。

而且 **GUI 和 CLI 行为相反**：`src/desktop_ui.py:61` 把这四项都留空（`'thickness':'','radius':'','angle':'','k_factor':''`），符合规则；CLI 却有硬编码默认值。同一份计划从两个入口生成会得到不同的 provenance 声明。项目已经有过同类整改先例（`feat/generator-no-default-k` 移除了 `DEFAULT_BEND_K_FACTOR = 0.44`），t/R/angle 是同一问题的残留。

**修复方案**（分两步，风险不同）：
- **D1-a（低风险，建议立即做）**：让 `parameter_source` 说真话。区分"操作员显式提供"与"CLI 默认值"，默认值顶替的项写入新增字段 `parameter_defaults_applied`，并进 `pending`。不改变任何数值行为，现有测试不受影响。
- **D1-b（行为变更，需用户决定）**：把 `--thickness/--radius/--angle` 默认值改为 `None`，缺参数就报 `pending`/拒绝，与 GUI 对齐。**会影响依赖默认值的现有测试与既有脚本调用**，属于行为破坏性变更，需单独确认。

### D2 —【高】README 文档化的交接包流程直接跑不通

**现象**：严格按 README 连续执行

```bash
python work/prepare_test_handoff.py --out <dir> --revision 546547a   # exit 0，报 "package"
python work/verify_test_handoff.py <dir>                             # exit 1，failed
```

verify 报 `{"status":"failed","error":"[Errno 2] No such file or directory: '...\\HANDOFF.json'"}`。

**根因**：`prepare` 的 `--out` 实际写出的是一个 **zip 归档**（295 个条目，根目录含 `HANDOFF.json`），而 `verify` 的入参是 **已解压的文件夹**（其 `--help` 写 `positional arguments: folder`）。中间缺一步"解压"，且：
1. `prepare` 不给产物加 `.zip` 扩展名 → Windows 下用户看到一个无扩展名的 824 KB 二进制文件，无法双击、无法判断类型；
2. `prepare` 的输出把它叫 `"package"`，没有任何"这是压缩包，请先解压"的提示；
3. README 第 26 行只说"可用 prepare 创建，校验入口为 verify"，未提解压；
4. 两个脚本的 `--help` 都没有说明。

**验证**：手工解压后 `verify` 返回 `{"status":"verified","revision":"546547a","mismatches":[]}`，exit 0。**工具本身是好的，断的是文档和产物命名。**

**修复方案（低风险）**：`prepare` 自动补 `.zip` 扩展名；输出 JSON 增加 `"kind":"zip"`、`"extract_then_verify":<命令>` 提示；`verify` 在收到 zip 而非目录时给出明确指引（"这是压缩包，请先解压再校验"）而不是裸 errno；README 与两个 `--help` 补上解压步骤。

### D3 —【中】`ql --config` 对仓库自带示例直接抛未捕获 traceback

**现象**：

```bash
python work/project.py ql --action plan --config examples/ql5050px_pipeline.json
```

```
AttributeError: 'list' object has no attribute 'get'
  File "src/ql5050px/workflow.py", line 33, in machine_plan
```

**根因**：`examples/ql5050px_pipeline.json` 是 **list**（6 个元素的作业清单），其余 7 个 `ql5050px_*.json` 都是 dict。`machine_plan`（`src/ql5050px/workflow.py:33`）假定 dict。`work/project.py:48` 只捕获 `(OSError, ValueError, KeyError, TypeError)`，**不含 `AttributeError`**，所以裸 traceback 直接甩给用户。

用户视角的问题有三层：仓库自带的示例跑不了；错误是 Python 内部 traceback 而不是可读提示；而且没有任何指引告诉用户"这个文件是给 `batch` 用的，不是给 `ql --config` 用的"。

**修复方案（低风险）**：在 `work/project.py` 读完 config 后校验类型，非 dict 时抛 `ValueError` 并给出清晰信息（指明该文件是作业清单、应改用 `batch`，或列出可用的 dict 示例）。沿用现有 `except ValueError` 分支即可输出干净 JSON，无需扩大捕获范围。

### D4 —【中】Windows 中文控制台乱码（GBK / UTF-8 冲突）

**现象**：代码页 936 下运行 `python src/sw_tool_cli.py --help`，全部中文帮助是乱码：

```
·ӽ / ͲһɣSolidWorks ˣ
--input INPUT         DWG / DXF ͼֽ·
```

**根因**：`sys.stdout.encoding = gbk`、`locale.getpreferredencoding() = cp936`，源码是 UTF-8。实测输出文件按 GBK 解码可得正确中文，按 UTF-8 解码失败。

**影响面**：传统 cmd（chcp 936）下勉强能看；但 **Windows Terminal / PowerShell 7 / VS Code 内置终端 / GitHub Actions 日志 / 重定向到文件 / 管道给其他程序或 AI 客户端** 全是 UTF-8，一律乱码或 `UnicodeDecodeError`。本次测试若不显式设 `PYTHONIOENCODING=utf-8`，所有中文输出都不可读。

注意：项目内部子进程调用已经在用 `-X utf8`（见 `app.py:191`、batch 命令里的 `python -X utf8 -m src.a01_parametric.cli`），说明作者已知这个问题，只是 **没有在入口进程自身统一处理**。

**修复方案（低风险）**：在各 CLI 入口（`work/project.py`、`src/sw_tool_cli.py`、`work/ai_gateway.py`、`app.py`、`src/a01_parametric/cli.py`）启动时对 `sys.stdout/stderr` 做 `reconfigure(encoding='utf-8', errors='replace')`，收敛为一个共享小工具函数。`errors='replace'` 保证任何代码页下都不崩。

### D5 —【中】`sw_live` 在 Windows 上谎报平台

**现象**：Windows 上运行整机参数预检，输出 `"platform": "Windows"` 却同时输出 `"sw_live": "not_applicable_on_linux"`。

**根因**：字符串 `not_applicable_on_linux` 硬编码在 15+ 处源文件（`src/a01_parametric/solver.py:85`、`src/a01_parametric/cli.py:88`、`src/sw_api/apply.py:43`、`src/sw_api/mock.py:29,43`、`src/sw_api/equation_repair.py:63`、`src/sw_api/win32com_backend.py:57`、`src/sw_api/windows_execution.py:21`、`src/a01_next/{mate_check,drawing_export,sheet_metal_hook}.py` 等），并被多个测试断言。

同时项目里 **已经存在第二个语义相同的哨兵值** `not_run_simulation_only`（`work/run_cloud_tests.py` 输出、`results/cloud/result.json`）。两个哨兵并存、且其中一个在 Windows 上事实错误。

**风险评估：中高，本计划书暂不改。** 这不是纯粹的字符串替换：它是项目证据纪律的一部分，被 `tests/test_a01_parametric.py:32,156,182`、`tests/test_a01_next_track.py:27`、`tests/test_sw_api_adapter.py:27`、`tests/test_sw_transaction.py:138` 断言，并出现在 `TASK_STATUS.md`、`results/cloud/result.json` 等 **已归档证据** 中。改动会让新证据与历史证据字段值不一致，影响跨轨复核时的可比性。建议由 Codex 决定是否统一、以及是否保留旧值别名，再单独开分支执行。

### D6 —【低】`turn_part.py` 在 Python 3.14 触发 `SyntaxWarning: 'return' in a 'finally' block`

**现象**：跑测试即出现 `src/turned_part.py:1075: SyntaxWarning: 'return' in a 'finally' block`。

**根因**：`generate_turned_part` 的函数级 `finally`（`src/turned_part.py:1027`）内部，第 1074-1075 行有意 `return kept` —— 当 COM 保存后失败但零件实际已写出时，用返回值压掉在飞的异常，实现"保留零件、不 ExitApp"的恢复语义。这是 **刻意设计**，不是笔误。

**风险评估：高，本计划书不改。** 要消掉警告必须把清理+恢复逻辑从 `finally` 里搬出来重排控制流，而这段正是原生 COM 生命周期与恢复语义的核心。按项目"低风险先修、高风险只出计划"的约定，此项留作独立议题，需配合实机复测。

### D7 —【低】面向用户的错误信息是裸 errno / 内部异常文本

**样本**：
- `{"status": "failed", "error": "[Errno 2] No such file or directory: 'runtime\\does-not-exist.json'"}` —— 注意 **双反斜杠**，路径被二次转义，用户看不懂也不便复制
- HTTP 400 直接回 `{"error": "Expecting value: line 1 column 1 (char 0)"}` —— Python json 内部异常文本外泄

**修复方案（低风险）**：文件类错误统一转成人话（`manifest 不存在：<路径>`），路径用正斜杠原样呈现；HTTP 400 改为固定文案 `invalid JSON body`，不回显解析器内部位置信息。

## 3. 可用性改进（不是 bug，但用户会卡）

| # | 问题 | 证据 | 建议 |
|---|---|---|---|
| U1 | `work/project.py --help` 里 `status`/`doctor`/`batch` **没有任何说明**，只有 `ql` 有 | `work/project.py:14,15,22` 建子命令时未传 `help=`，对比第 16 行 | 补 `help=`；加 epilog 示例 |
| U2 | 退出码 0/1/2/3 的语义只写在 `docs/project-testing.md:71`，CLI 里完全查不到 | 用户跑完看到 exit 3 无从判断 | 在 `--help` epilog 里写明退出码含义 |
| U3 | `batch`/`ql` 的位置参数与选项 **无 help 文本** | `batch --help` 只有 `manifest` 一个裸词 | 逐项补说明，并指向 `examples/` |
| U4 | `doctor` 只吐原始 JSON，**没有结论**；`desktop_display_tested` 永远是 `false`，从不真测 | `python work/project.py doctor` | 增加人类可读的 PASS/WARN 汇总行；`--json` 保留原样 |
| U5 | `run_cloud_tests.py` 写文件用 `ensure_ascii=False`，打印到控制台却用 `ensure_ascii=True`，中文 skip 原因显示成 `\u6d4b\u8bd5...` | `work/run_cloud_tests.py:50` vs `:51` | 第 51 行改 `ensure_ascii=False` |
| U6 | 全仓库 **没有 `--version`** | grep 无命中 | 主要入口加 `--version`，输出 revision |
| U7 | `batch` 依赖 `examples/project_smoke.py` 先生成 `runtime/whole-project-smoke/jobs.json`，先跑 batch 会得到晦涩报错 | README 命令顺序隐含依赖 | 报错时提示"请先运行 examples/project_smoke.py" |
| U8 | 入口分散在 6+ 处（`work/project.py`、`src/sw_tool_cli.py`、`app.py`、`a01.py`、`drawing_trial_app.py`、`python -m src.a01_parametric.cli`），新用户无从下手 | `status` 输出里各模块 `entry` 字段各不相同 | 见 A1 |
| U9 | `--legacy-ui` 被 `argparse.SUPPRESS` 隐藏 | `app.py:41` | 若仍需保留，给个说明；否则明确弃用路径 |

## 4. 建议新增

- **A1 一键自检入口**：`python work/project.py quickstart`（或 `python -m swai doctor --full`），按序跑 环境检查 → 冒烟 → 合成 DXF 识别 → 交接包 prepare/verify 往返，最后给一张人类可读的通过/失败表。现在新用户要自己拼 5 条命令才能确认装对了。
- **A2 示例配置自检**：CI 里加一条测试，遍历 `examples/*.json`，断言每个文件能被它文档标注的那个入口消费。D3 这类"自带示例跑不通"的问题本可以自动拦住。
- **A3 输出模式开关**：主要 CLI 统一支持 `--json`（机器读，当前行为）与 `--text`（人读，默认给结论）。现在所有命令都只吐大段 JSON，人在终端里很难读。
- **A4 计划溯源字段**：在钣金计划里记录每个参数"来自操作员 / 来自默认值 / 来自图纸识别"，配合 D1-a 落地，让 `plan_id` 的指纹真正覆盖参数来源。

## 5. 修复计划与风险分级

### 第一批：低风险，本轮直接做（不改数值行为、不改证据字段）

| 编号 | 内容 | 涉及文件 |
|---|---|---|
| F1 | D1-a：`parameter_source` 说真话，新增 `parameter_defaults_applied`，默认值项进 `pending` | `src/sheet_metal_pipeline.py`、`src/sw_tool_cli.py` |
| F2 | D2：交接包补 `.zip` 扩展名 + 输出解压指引 + verify 识别 zip 给明确提示 + README/`--help` 补步骤 | `work/prepare_test_handoff.py`、`work/verify_test_handoff.py`、`README.md` |
| F3 | D3：`ql --config` 校验 config 必须是 dict，非 dict 给可读指引 | `work/project.py` |
| F4 | D4：入口统一 UTF-8 输出（`errors='replace'`） | `work/project.py`、`src/sw_tool_cli.py`、`work/ai_gateway.py`、`app.py`、`src/a01_parametric/cli.py` |
| F5 | D7：文件类错误改人话、去双反斜杠；HTTP 400 不外泄内部异常文本 | `work/project.py`、`work/ai_gateway.py` |
| F6 | U1/U2/U3：补全子命令 help、退出码 epilog、示例指引 | `work/project.py` |
| F7 | U5：控制台输出改 `ensure_ascii=False` | `work/run_cloud_tests.py` |
| F8 | U6：主要入口加 `--version` | `work/project.py`、`src/sw_tool_cli.py` |

**每批完成后必须重跑** `python work/run_cloud_tests.py`，要求仍是 **0 failures / 0 errors**，且 skipped 不增加（当前基线 6 项）。新增行为要补对应测试。

### 第二批：需用户/Codex 决定，本轮 **不动**

| 编号 | 内容 | 为什么需要确认 |
|---|---|---|
| P1 | D1-b：移除 `--thickness/--radius/--angle` 默认值，与 GUI 对齐 | 行为破坏性变更，影响依赖默认值的既有脚本与测试 |
| P2 | D5：统一 `sw_live` 哨兵值、修掉 Windows 上的 `not_applicable_on_linux` | 触及 15+ 源文件、4+ 测试断言与已归档证据字段，影响跨轨复核可比性 |
| P3 | D6：重排 `turned_part.py` 的 `finally` 恢复控制流 | 原生 COM 生命周期与恢复语义核心，需实机复测配合 |
| P4 | A1–A4：新增入口与能力 | 属于新功能，需先定优先级 |

## 6. 验收清单（第一批完成后逐项核对）

```bash
# 1. 基线不退化：期望 0 failures / 0 errors / skipped 仍为 6
python work/run_cloud_tests.py

# 2. D1-a：不传参数时，输出必须显示默认值来源，且 t/R/angle 进 pending
python src/sw_tool_cli.py --mode sheet --input runtime/whole-project-smoke/synthetic-plate.dxf --plan-only
#   期望：parameter_source 不再是无条件的 explicit_operator_inputs
#         parameter_defaults_applied 含 thickness_mm/radius_mm/angle_degrees
#         pending 含这四项（含 k_factor）

# 3. D2：文档流程一次跑通
python work/prepare_test_handoff.py --out <tmp>/pkg --revision <rev>   # 产物应带 .zip
python -c "import zipfile;zipfile.ZipFile(r'<tmp>/pkg.zip').extractall(r'<tmp>/ex')"
python work/verify_test_handoff.py <tmp>/ex                            # 期望 verified / exit 0
python work/verify_test_handoff.py <tmp>/pkg.zip                       # 期望：提示先解压，而非裸 errno

# 4. D3：自带示例不再抛 traceback
python work/project.py ql --action plan --config examples/ql5050px_pipeline.json
#   期望：干净 JSON 错误 + exit 1，说明该文件是作业清单、应改用 batch

# 5. D4：不设 PYTHONIOENCODING、不改代码页，中文仍可读
python src/sw_tool_cli.py --help | python -c "import sys;d=sys.stdin.buffer.read();print(d.decode('utf-8')[:200])"
#   期望：UTF-8 解码成功，中文正常

# 6. U1/U2：帮助信息完整
python work/project.py --help      # 期望 status/doctor/batch/ql 都有说明 + 退出码 epilog
python work/project.py --version   # 期望输出 revision
```

**不得声称的内容**：以上任何一条通过，都 **不代表** SolidWorks 实机通过、不代表机械工程验收、不代表 36 项原始 pending 特征合约已通过。`mechanical_acceptance` 仍是 `unverified`。

## 7. 本次测试留下的工作区状态

`python work/run_cloud_tests.py` 会改写 **被 git 跟踪的** `results/cloud/latest.json` 与 `results/cloud/latest.log`（把 Linux/3.12.3/739 的基线覆盖成 Windows/3.14.7/775）。这是该脚本既有的证据记录行为，不是本次引入的缺陷，但意味着：**任何提交前必须先还原这两个文件**，否则会用本次 Windows 模拟结果覆盖仓库里既有的云端证据。`runtime/` 已被 `.gitignore` 忽略，不受影响。

## 8. 2026-11-05 续测与修复验收（会话 d9c44ea4）

### F1–F9 阶段结论（后续批准的 P1 与最新结果见 §9）

低风险 F1–F9 已接续修补并通过离线回归；**尚未达到生产放行条件**。仅修改 C 盘会话工作副本，未提交、未推送、未替换 D 盘生产程序、未执行原生 CAD 生成。

- 最终全量：**800 ran / 794 passed / 0 failures / 0 errors / 6 skipped**，39.815 秒，跨进程锁通过。前一轮 799 项也通过；追加只读标志防误操作回归后再跑至 800 项。
- 原有缺省 angle 回归和 10 秒性能测试均通过；没有放宽阈值或新增 skip。
- 6 项跳过仍是符号链接权限、缺失 DWG/原始样本、缺少 LibreDWG 以及 Windows 上不适用的 Linux 拒绝用例，不算实测通过。
- 19 组功能命令完成：doctor/status、隔离运行的 project_smoke、batch、QL plan/pipeline/低层 worker、A01 预检、滚筒识别、车件规划、钣金缺省/显式规划、矛盾标志拒绝、另一钣金规划入口、MCP stdio、交接包创建/解压验证/误传 zip/解压副本版本。
- A01 返回 3 是正确的 review_required。功能验收脚本首次误写期望 0，核对计划状态后修正；没有修改程序来把 pending 冒充通过。
- 16 项真实 Tk 界面回归通过（合成 DXF 概览、批量只读预检、队列保留、参数变化撤销确认等）。另实际启动工作台并观察到工艺参数留空；手动文件选择时发现并发桌面操作切到客户图纸目录，立即停止输入，未由本会话打开该客户图纸。不能称手动 GUI 全链路或 SolidWorks 实机通过。

### 修复与补充发现

1. F1：保留历史 t/R/angle 数值；缺省项进入计划 pending，单件/批量 done 事件带 parameter_source、parameter_defaults_applied、parameter_review_required，提示明确列出填充值。重用同一 argparse Namespace 不丢失来源。`work/run_sheet_metal.py` 没有数值兜底，缺值本来就是 None/pending，因此不传 defaulted_parameters，已用真实 CLI 验证。
2. F2：补 .zip、解压指引及独立 verify UTF-8；非法 manifest 顶层/files/revision 返回 failed JSON，越界条目不读包外文件。
3. F3：修正原计划的入口误判：`examples/ql5050px_pipeline.json` 应交给 `examples/ql5050px_worker.py`，不是 `work/project.py batch`。QL 和 batch 非法 JSON 形状干净拒绝；共享 QL machine_plan 也校验对象类型。
4. F4–F9：主要入口 UTF-8、文件错误人话提示、HTTP 坏 JSON 固定 400、I/O 故障固定 500 不回传内部路径、help/退出码/示例说明、真实版本及 dirty 标记、doctor PASS/WARN 与未验边界、legacy-ui 说明。
5. 追加防误操作：原 `--batch --plan-only`/`--analyze-only` 会进入生成 runner（用 mock 已复现，不涉及原生调用）。现冲突组合和非钣金 `--batch` 均在进入 runner 前以 exit 2 拒绝。
6. `run_cloud_tests.py` 新增 `--output-dir`；本轮所有全量证据写入 runtime 独立目录。已校验源码快照和归档 latest.json/latest.log 哈希未变化，不需要执行任何破坏性还原。

### 本轮证据位置

以下均相对本工作副本：

- `runtime/validation-d9c44ea4/final-regression/latest.json`：最终测试统计、skip 与待验边界。
- `runtime/validation-d9c44ea4/final-regression/latest.log`：逐项测试结果。
- `runtime/validation-d9c44ea4/final-source-snapshot.json`：被测改动文件 SHA-256、归档证据哈希。
- `runtime/validation-d9c44ea4/functional/summary.json`：19 组功能验收；同目录保存每条 stdout/stderr。
- `runtime/validation-d9c44ea4/functional/handoff.zip`：仅用于验证交接往返，不是生产发布包。沿用 tracked-only 策略，两个未跟踪新增测试不在包内；完整 800 项结果来自当前工作树，不能移植为该包的测试通过声明。

重跑全量（请使用新的证据目录）：

```bash
python work/run_cloud_tests.py --output-dir runtime/<新证据目录>
```

### 投产阻塞与下一步决策

- 此阶段 P1 尚待批准：取消直连 CLI 历史默认值，缺板厚/半径/角度就拒绝生成。此阶段仅标明来源，没有改变历史数值和生成行为；随后用户已批准并完成，见 §9。
- P2/P3 未改：统一 sw_live 证据字段、重排 COM finally 恢复逻辑；后者必须配套实机恢复/保存/退出会话核验。
- 12 项真实 OEM 映射、36 项原始特征合约、装配/原生工程图等未完能力仍待验，不因本轮测试通过而转为完成。
- 本机 Grok Bot 应用隔离工作副本实测：显式参数生成、保存后重开、K 因子读回、折弯/展开尺寸、失败保留零件及独占会话清理；由另一轨核对证据后，再由机械负责人按图纸公差和工艺要求放行。
- 本轮未创建 commit 或 PR。发现其他操作留下的 `gemini_fix_f1_and_env.patch`，未改动、未应用、未删除；不要把它当成本轮完整交付补丁。

## 9. P1 获批后完成：取消钣金 CLI 默认值（最新验收）

用户在本会话问询中选择“取消默认值（推荐）”，批准缺少板厚、半径或角度的生成请求直接拒绝。

- 删除 `SHEET_BEND_DEFAULTS` / `apply_sheet_bend_defaults`，不再把未填的工艺参数补成 1.2 / 1.2 / 90。
- 单件与批量生成要求显式传入 `--thickness`、`--radius`、`--angle`；缺一项或全部缺失返回 error 事件、`cad_executed=false`、exit 2。
- 检查在主 CLI 启动独占 SolidWorks/任务 STA 前执行；直接调用两个 runner 也在读图和创建输出目录前拦截。即使是 DWG 且传入 `--sw-exe`，缺参也不会先启动转换会话。
- `--plan-only` 可缺参：参数保持 null，进入 pending，`parameter_defaults_applied=[]`；重复调用不填值。`--analyze-only` 不需要工艺参数。
- 单件/批量 done 只标注显式输入，defaults 列表为空；移除本轮 F1 中临时引入的默认值复核布尔字段。`mechanical_acceptance` 仍是 unverified。
- 2 个旧测试补显式参数，以继续覆盖原本的折弯注释拒绝和 K 因子读回门槛；没有把原断言改成缺参拒绝来掩盖原功能回归。显式参数的几何值、K 门槛、COM 生命周期未改。
- 先通过 27 项定向回归，再通过完整 **802 ran / 796 passed / 0 failures / 0 errors / 6 skipped**（43.806 秒），跨进程锁通过；10 秒性能测试仍通过。
- **23 组功能命令全部通过**，比上一阶段增加单件/批量 × DXF/DWG 的实进程缺参拒绝检查；既有 QL、整机预检、滚筒/车件、MCP、交接包再次验证。
- P1 验收期间及完成时被测源码与归档证据哈希一致。一次长 shell 命令解析失败发生在执行前，改成本地脚本后正式测试成功；没有跳过失败测试。

最新证据以以下文件为准（§8 是历史阶段记录，不是当前源码的最终证据）：

- `runtime/validation-d9c44ea4/p1/regression/latest.json`
- `runtime/validation-d9c44ea4/p1/regression/latest.log`
- `runtime/validation-d9c44ea4/p1/source-snapshot.json`
- `runtime/validation-d9c44ea4/p1/functional/summary.json` 与同目录逐项 stdout/stderr。
- `runtime/validation-d9c44ea4/p1/functional/handoff.zip` 仍仅为 tracked-only 交接往返样本，未包括两个未跟踪新增测试，不是已认证发布包。

**投产尚未放行。** P1 已完成；P2 证据字段、P3 原生恢复控制流、真实 OEM 映射/特征合约及本机 SolidWorks/机械验收仍未完成。按 `docs/p0-sheet-metal.md` 的现行契约，由本机 Grok Bot 在隔离工作副本完成正式独占入口、生成/重开/参数读回/展开尺寸与失败恢复核验，再由另一轨复核并进行机械验收。未提交、未推送、未替换用户生产程序。

## 10. 桌面工作台视觉改版（不改业务语义）

用户反馈旧界面"机械老旧死板"。本轮只改 `src/desktop_ui.py` 的呈现层与 `tests/test_desktop_ui.py` 的一项布局回归，不新增云功能、不改 CAD 安全门槛。

- 配色：浅雾蓝底 `#F3F6FB`、鸢尾蓝主色 `#4965CF`、薄荷绿校验色 `#397E75`；输入框白底细边、聚焦点亮蓝边，替代原先全灰平面控件。
- 导航：分组为"设计空间 / 检查与输出 / 系统"，选中项白底蓝字加粗；所有按钮带悬停反馈（禁用态不触发），并有回归断言。
- 主区：hero 卡片含纯 Tk 绘制的折板示意图（明确标注"折板示意 · 非 CAD 结果"）、大标题与主行动按钮；下方钣金/滚筒/整机三张语义色任务卡片，窄窗口自动收成单行标题。
- 输入编辑器改为卡片式，"发送"为主按钮；任务参数抽屉的"加入任务队列 / 立即运行"固定在抽屉底部，1000×700 下不再被挤出视野。
- 保留：只读预检、确认撤销、缺参拒绝、"未生成模型/不能作为生产验收"等全部提示文案与队列语义；弹窗标题与控件层级未动，既有 16+ 项 Tk 回归继续通过。

验证：

- 桌面定向回归 **40 项通过**（含新增 `test_small_window_keeps_actions_and_hover_feedback`）。
- 全量离线回归 **1327 ran / 1319 passed / 0 failures / 0 errors / 8 skipped**，跨进程锁通过；8 项跳过均为环境限制（符号链接权限、缺 DWG 样本、LibreDWG、Linux 专用），与本轮改动无关。
- 实际启动工作台截图核对主界面与参数抽屉两轮；输入框初版灰底易误读为禁用，已改白底后复查。测试实例已关闭。
- 证据：`runtime/validation-d9c44ea4/ui/regression/latest.json`、同目录 `latest.log` 与 `source-snapshot.json`（含归档证据哈希，校验未变化）。

注意：本会话期间工作树被其他操作并行扩充（参数化建模、AI 连接、项目交付入口与对应测试），因此全量基数由 802 增至 1327；界面改版保留了这些新增入口，只调整其视觉与排布。视觉改版同样**不代表** SolidWorks 实机或机械验收。


