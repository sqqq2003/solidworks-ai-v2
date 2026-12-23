---
name: solidworks-nonstandard-delivery
description: End-to-end engineering workflow & safety guardrails for driving the solidworks-ai-v2 54-tool MCP Server on non-standard automation, conveyor systems, sheet metal fabrication, BOM costing, and shop-floor delivery packages.
---

# SolidWorks 非标自动化全链路交付 Agent 规程 (`solidworks-ai-v2`)

本 Skill 规范 AI Agent 调用本地 `sw_mcp_server`（`v0.11.0`，共 54 个工具）时的工程作业顺序、单位防错红线与人工签认闭环。

---

## 一、不可逾越的安全与质量红线（违反即阻断）

1. **绝不直接覆盖或篡改用户原文件**：
   - 所有批量重命名、断链重链、外部标准件活动化、子装切柔性、DXF 清洗、激光展开与属性批量写回，**必须输出到全新独立目录**（`out_dir != source_dir`），并检查返回字段 `source_unchanged == True`。
2. **绝不替工程师签字批准投产**：
   - 所有工具输出强制保持 `production_approved == False`，任何自动化审计通过均仅作为「待人工放行」证据，最终发外协生产必须经工程师核验签认。
3. **绝不猜测或插值本厂折弯扣除与外购单价**：
   - 板厚/R角/角度未精确命中 `craft_get_config` 规则时，必须停止并返回 `pending_confirmation` 请求人工确认折弯扣除或实测反算。
   - 外购件在手工单价与 `purchased_price_catalog` 均无记录时，诚实列入 `unpriced_items`，禁止编造价格。
4. **单位防错（COM 米 vs 工程毫米）**：
   - SolidWorks 原生 COM 内部统一为 **米 (m)** 与 **弧度 (rad)**；本 MCP 工具与用户交互层统一接收和返回 **毫米 (mm)** 与 **度 (°)**。调用外部 COM 或检查结果时务必核对量级，避免缩小/放大 1000 倍。
5. **写后必读闭环验证 (Read-Back Verify)**：
   - 任何涉及三维写属性、重命名引用替换、配置切换或 DXF 副本修改的操作，必须读取结果清单、哈希或边界框验证无误后才可汇报完成。

---

## 二、标准作业编排顺序（Golden Workflow）

1. **订单接单体检 & 规范整理**：
   - 先调用 `sw_doctor` + `craft_get_config` 摸清本机环境、SolidWorks 与折弯规则。
   - 用 `order_preflight` 扫描订单文件夹；若存在零件名称含 `-副本`、无统一图号问题，调用 `batch_rename_assembly_tree` 在隔离副本内刷新引用并赋予统一图号。
   - 用 `audit_custom_properties` 核查图号/材质/板厚/外购属性缺失项。
2. **改型评估、外购选型与下载件活动化**：
   - 调用 `evaluate_conveyor_drive`、`calculate_belt_chain_drive`、`rollup_pneumatic_kit`、`check_beam_deflection`、`evaluate_iso_fit` 完成机电参数与受力/公差校核。
   - 外部下载的 STEP/X_T 死块标准件，先用 `scan_external_standard_part` 只读拆出定子/动子，再调用 `mobilize_standard_part`（优先查 `manage_mobilized_standard_parts` 复用库）；现有总装内被锁死的标准件用 `toggle_assembly_flexible_subassemblies` 切柔性或切极限配置做干涉复检。
3. **结构、公差与工艺防错审计**：
   - 钣金展开图：先跑 `audit_pem_fasteners`（拦截压铆底孔画成攻丝孔及边距鼓包）与 `clean_laser_dxf`（闭合/去重线/清文字层）及 `dfm_preflight`。
   - 机加装配：跑 `audit_gdt_and_dfa_clearance` 检查形位公差基准漏标、精密配合粗糙度不匹配，以及螺栓扳手/套筒安装空间干涉；配合 `audit_mated_hole_pairs` 查对接孔同轴度与 `rollup_fastener_bom` 防止漏买垫圈/防松螺母。
4. **出图、打包与客户/质检交付**：
   - 调用 `run_full_delivery` / `generate_five_sheets` / `export_machined_steps`（自动过滤标准件导出机加 3D STEP）。
   - 来料检验需要时调用 `generate_drawing_fai_balloon` 自动生成红圈气泡图与 FAI 首件检验表。
   - 散装工程图用 `bundle_drawings_by_bom_pdf` 按 BOM 序合订并按 A2/A3/A4 分包；发客户确认外形用 `export_customer_envelope_step` 脱敏隐去内部机构与成本属性；物流发运前调用 `plan_shipping_crates` 做货车/海运集装箱超宽超高预警。
5. **报价汇总与放行总检**：
   - 先用 `manage_purchased_price_catalog` 匹配本厂历史采购价（对过期报价提醒复核），再跑 `rollup_machine_quote`。
   - 最后必须调用 `evaluate_pre_release_gate`（联动 `get_shop_floor_lessons` 机型历史踩坑防呆清单）出具 6 项红绿灯报告交工程师人工签认。
