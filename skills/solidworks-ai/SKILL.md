---
name: solidworks-ai
description: SolidWorks 2025 engineering automation skill for Chutu-consistent 5-sheet DXF packs, thickness-grouped laser flat-pattern DXF batch export, Excel cutting/procurement summaries, copy-only custom-property writing, visual self-review, and tamper-evident workshop packaging.
---

# SolidWorks AI V2 — 机械制造自动化技能手册

本技能帮助 AI Agent 安全驱动本地 SolidWorks 2025 与离线 CAD 交付引擎。所有命令、MCP 工具和写入均受严格的只读原件保护与制造待审边界约束。

## 核心规则（必须严格遵守）

1. **原件只读保护**：
   - 绝不直接覆盖或修改 `D:\工程\出图自动化\*`、`D:\工程\下料图\*` 或客户 `.SLDASM` / `.SLDPRT` 原件。
   - 修改模型属性或尺寸前必须复制到新输出目录（如 `batch-props --write` 自动在 `--out/models/` 生成副本并校验证书哈希）。
2. **串行 SolidWorks COM 约束**：
   - 本机同时只允许一个受控 SolidWorks 会话运行，禁止并发调用 `five-sheets`、`export-laser-dxf` 或 `batch-props`。
3. **本厂固定钣金折弯规则（严禁插值）**：
   - 采用 SolidWorks **中心折弯线** + **每弯扣除**：
     - `2 mm`（R1, 90°）→ `BD = 3.3 mm`
     - `3 mm`（R1, 90°）→ `BD = 5.0 mm`
     - `4 mm`（R1, 90°）→ `BD = 6.8 mm`
   - 其余板厚/R角/角度一律返回 `pending_confirmation`，禁止用 K 值私自外推替代。
4. **未批准投产红线**：
   - 所有交付清单、Excel、DXF 与视觉自检报告均显式保持 `"production_approved": false`，待工程目视复核后方可投产。

## 推荐 Python 运行环境

使用包含完整依赖（`ezdxf`、`tkinter`、`Pillow`、`matplotlib`、`openpyxl`、`pywin32`）的统一环境运行：

```powershell
python -X utf8 work/project.py doctor
```

确认输出中的 `"single_python_unified": true`。

## CLI 常用命令

| 场景 | 命令 |
|---|---|
| 环境与模板诊断 | `python -X utf8 work/project.py doctor` |
| 公司五张套图 DXF | `python -X utf8 work/project.py five-sheets --asm <总装.SLDASM> --sw-exe <SLDWORKS.exe> --out <新目录> --order <单号> --revision R01` |
| 实机展开嵌套替换钣金图 | 在上条附加 `--laser-manifest <laser_export_manifest.json>` 或 `--live-banjin` |
| 整机按板厚激光 DXF + Excel | `python -X utf8 work/project.py export-laser-dxf --asm <总装.SLDASM> --sw-exe <SLDWORKS.exe> --out <新目录> --sets <套数>` |
| 联合采购与下料 Excel 汇总 | `python -X utf8 work/project.py export-excel --five-sheets-manifest <json> --laser-manifest <json> --out <汇总.xlsx> --sets <套数>` |
| 副本批量写自定义属性 | `python -X utf8 work/project.py batch-props --write --source <零件或总装> --out <新目录> --sw-exe <SLDWORKS.exe> --prop 订单号=... --drawing-prefix 650H-` |
| 整单全链路一键交付 | `python -X utf8 work/project.py full-delivery --asm <总装.SLDASM> --sw-exe <SLDWORKS.exe> --out <新目录> --order <单号> --revision R01 --sets <套数>` |
| 确定性视觉与 DXF 自检 | `python -X utf8 work/project.py visual-review --pack <输出目录>` |
| 启动 Stdio MCP Server | `python -X utf8 work/project.py mcp-server` |

## Stdio MCP 工具列表

1. `sw_doctor` — 只读检查 Python 依赖、本机 SW 与 Chutu 模板目录
2. `craft_get_config` — 读取本厂工艺规则与精确匹配折弯扣除量
3. `generate_five_sheets` — 生成公司五张套图 DXF（及 5 页合订本 PDF）与预览 PNG
4. `export_assembly_laser_dxfs` — 整机按板厚分组导出激光 DXF、折弯参考与闭合审计
5. `export_excel_summary` — 生成四页带公式采购/下料/重量汇总 Excel（或 CSV 备选）
6. `batch_custom_properties` — 只读读取或安全副本写入并重开核验 SW 自定义属性
7. `audit_drawing_visual` — 确定性 PNG 分辨率/留白/裁剪/红线与 DXF 文字碰撞自检
8. `build_workshop_package` — 自动扫描清单并构建带 SHA256 校验的车间交付包
9. `run_full_delivery` — 一键执行全链路（激光分厚DXF -> 真钣金五张套图/合订本PDF -> Excel汇总 -> 视觉自检 -> 车间交付包）

详情请参阅 `docs/MCP_SETUP.md`。
