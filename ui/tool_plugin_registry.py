# -*- coding: utf-8 -*-
"""声明式工程工具插件注册表（借鉴 Xarial CAD+ Toolset / VS Code Contribution Points 架构；零顶层 tkinter / COM 导入）。

新工具只需新增纯 Python 后端模块 + 独立 `ui/dialogs/<domain>.py` 弹窗函数，并在本注册表声明一条 `ToolPluginSpec`
（或运行期调用 `register_tool_plugin`），即可自动同时挂载到：
1. 全局 `Ctrl+K` 命令面板（`ui/command_palette.py`）；
2. 顶部「工具 ▾ → 专业工程工具箱 (按工序) ▸」分类级联菜单；
3. 各工作页顶栏的「🧰 工程工具箱 ▾」收口下拉菜单。
"""

from __future__ import annotations

from dataclasses import dataclass
import importlib
from typing import Any, Callable


VALID_PLUGIN_PAGES: frozenset[str] = frozenset({'home', 'order', 'sheet', 'resize', 'delivery', 'craft'})


@dataclass(frozen=True)
class ToolPluginSpec:
    """声明式工程插件工具描述符。"""

    id: str
    title: str
    short_label: str
    category: str
    menu_group: str
    page: str
    handler: str
    keywords: str
    pinned_on_page: bool = False
    extra_pages: tuple[str, ...] = ()

    def to_palette_dict(self) -> dict[str, str]:
        """转换为 `Ctrl+K` 命令面板检索字典结构（向后兼容旧 COMMAND_PALETTE_ENTRIES 契约）。"""
        return {
            'id': self.id,
            'title': self.title,
            'short_label': self.short_label,
            'category': self.category,
            'menu_group': self.menu_group,
            'page': self.page,
            'action': self.handler,
            'keywords': self.keywords,
        }


BUILTIN_TOOL_PLUGINS: tuple[ToolPluginSpec, ...] = (
    # ---- ① SW联动与项目管理 ----
    ToolPluginSpec(
        id='sync_active_sw',
        title='读取 SolidWorks 当前激活文档并接管',
        short_label='读取 SolidWorks 当前激活文档',
        category='SW 联动',
        menu_group='① SW联动与项目管理',
        page='home',
        handler='workbench:sync_active_solidworks_doc',
        keywords='读sw 当前打开 激活文档 getactiveobject active',
        pinned_on_page=True,
    ),
    ToolPluginSpec(
        id='order_project_hub',
        title='打开「订单项目总档案」（保存 / 跨日续做）',
        short_label='订单项目总档案 (保存 / 续做)…',
        category='项目管理',
        menu_group='① SW联动与项目管理',
        page='home',
        handler='ui.dialogs.project_hub_dialogs:open_order_project_hub_dialog',
        keywords='订单档案 项目保存 恢复 关机续做 hub workspace',
        pinned_on_page=True,
    ),

    # ---- ② 订单与模型整理 ----
    ToolPluginSpec(
        id='clone_master',
        title='从旧母版安全克隆新建订单（母版只读重链）',
        short_label='从旧母版克隆新建订单…',
        category='订单整理',
        menu_group='② 订单与模型整理',
        page='order',
        handler='ui.dialogs.order_dialogs:open_clone_master_dialog',
        keywords='母版 克隆 新建订单 重链 复制 master clone',
        pinned_on_page=True,
    ),
    ToolPluginSpec(
        id='batch_rename',
        title='装配树全链路批量规范重命名与图号同步',
        short_label='装配树批量规范重命名与图号…',
        category='订单整理',
        menu_group='② 订单与模型整理',
        page='order',
        handler='ui.dialogs.order_dialogs:open_batch_rename_dialog',
        keywords='重命名 改名 图号 副本 引用 order rename',
        pinned_on_page=True,
    ),
    ToolPluginSpec(
        id='batch_custom_props_order',
        title='整单模型自定义属性核查与副本批量写入',
        short_label='整单自定义属性核查与补齐…',
        category='订单整理',
        menu_group='② 订单与模型整理',
        page='order',
        handler='page:open_order_custom_properties',
        keywords='属性 材质 图号 厚度 custom properties',
        pinned_on_page=True,
    ),
    ToolPluginSpec(
        id='preview_3d_thumb',
        title='3D 模型缩略图与 STEP 几何复杂度速览',
        short_label='3D 缩略图与 STEP 复杂度速览…',
        category='订单整理',
        menu_group='② 订单与模型整理',
        page='order',
        handler='ui.dialogs.order_dialogs:open_selected_3d_preview',
        keywords='3d 缩略图 预览 ole step 复杂度 thumbnail',
        pinned_on_page=True,
    ),

    # ---- ③ 钣金与激光工艺 ----
    ToolPluginSpec(
        id='pem_audit',
        title='压铆螺母 / 压铆螺柱 / 拉铆螺母底孔防错核查',
        short_label='压铆/拉铆底孔防错核查…',
        category='钣金工艺',
        menu_group='③ 钣金与激光工艺',
        page='sheet',
        handler='ui.dialogs.sheet_dialogs:open_pem_fastener_audit_dialog',
        keywords='压铆 拉铆 底孔 螺母 螺柱 鼓包 pem rivet m6 m4',
    ),
    ToolPluginSpec(
        id='laser_dxf_clean',
        title='激光切割 DXF 拓扑体检与去重线净化副本',
        short_label='激光 DXF 拓扑体检与净化…',
        category='钣金工艺',
        menu_group='③ 钣金与激光工艺',
        page='sheet',
        handler='ui.dialogs.sheet_dialogs:open_laser_dxf_cleaner_dialog',
        keywords='激光 净化 重线 微缺口 闭合 dxf clean',
    ),
    ToolPluginSpec(
        id='sheet_blank_calc',
        title='切往工艺页 · 多道折弯展开料长与扣除值实测反算',
        short_label='多道折弯展开料长与扣除值反算',
        category='工艺参数',
        menu_group='③ 钣金与激光工艺',
        page='craft',
        handler='focus_page',
        keywords='折弯 展开 料长 扣除 k因子 craft',
    ),

    # ---- ④ 传动与气动选型 ----
    ToolPluginSpec(
        id='accessory_finder',
        title='选型配件与 3D 模型查找',
        short_label='选型配件与 3D 模型查找…',
        category='选型与装配',
        menu_group='④ 传动与气动选型',
        page='resize',
        handler='workbench:open_accessory_finder_dialog',
        keywords='找配件 选型配件 标准件 3d 模型 查找 电机 气缸 滑块 轴承 链轮 传感器 gh22 shf25 scs25luu my1b32 06b',
        pinned_on_page=True,
        extra_pages=('sheet', 'home'),
    ),
    ToolPluginSpec(
        id='conveyor_drive',
        title='输送线动力电机功率与减速比计算',
        short_label='输送线动力功率与速比选型…',
        category='选型与装配',
        menu_group='④ 传动与气动选型',
        page='resize',
        handler='ui.dialogs.selection_drive_dialogs:open_conveyor_drive_dialog',
        keywords='电机 功率 减速比 滚筒线 皮带线 扭矩',
        pinned_on_page=True,
    ),
    ToolPluginSpec(
        id='belt_chain_calc',
        title='链条偶数节 / 同步带 / 输送皮带周长与张紧槽',
        short_label='链条/同步带/皮带周长节数…',
        category='选型与装配',
        menu_group='④ 传动与气动选型',
        page='resize',
        handler='ui.dialogs.selection_drive_dialogs:open_drive_belt_chain_dialog',
        keywords='链条 链轮 同步带 皮带 周长 节数 张紧 htd 08b pvc',
    ),
    ToolPluginSpec(
        id='pneumatic_kit',
        title='气动回路耗气量校核 & 气管/磁开/阀岛配套',
        short_label='气动耗气量与防漏买配套…',
        category='选型与装配',
        menu_group='④ 传动与气动选型',
        page='resize',
        handler='ui.dialogs.selection_drive_dialogs:open_pneumatic_kit_dialog',
        keywords='气动 气缸 耗气量 anr 气管 磁性开关 调速阀 阀岛 二联件',
    ),
    ToolPluginSpec(
        id='rodless_sel',
        title='无杆气缸推包跨距与侧向弯矩选型',
        short_label='无杆气缸推包与节拍选型…',
        category='选型与装配',
        menu_group='④ 传动与气动选型',
        page='resize',
        handler='ui.dialogs.selection_drive_dialogs:open_rodless_selection_dialog',
        keywords='无杆气缸 推包 osp 弯矩',
    ),
    ToolPluginSpec(
        id='std_mount',
        title='标准件安装孔群预览',
        short_label='标准件支架安装配孔预览…',
        category='选型与装配',
        menu_group='④ 传动与气动选型',
        page='resize',
        handler='ui.dialogs.selection_drive_dialogs:open_standard_mounting_dialog',
        keywords='标准件 配孔 电机座 轴承座',
    ),

    # ---- ⑤ 标准件活动化与力学公差 ----
    ToolPluginSpec(
        id='std_part_mobilize',
        title='外部下载标准件一键活动化 (STEP/SLDASM)',
        short_label='外部标准件一键活动化 (STEP)…',
        category='选型与装配',
        menu_group='⑤ 标准件活动化与力学公差',
        page='resize',
        handler='ui.dialogs.mobilizer_dialogs:open_standard_part_mobilizer_dialog',
        keywords='外部标准件 下载 无法移动 活动化 气缸 导轨 铰链 step sldasm',
        pinned_on_page=True,
    ),
    ToolPluginSpec(
        id='flex_subassembly',
        title='总装子装配体一键切柔性 (Flexible) / 极限配置',
        short_label='总装子装配体一键切柔性…',
        category='选型与装配',
        menu_group='⑤ 标准件活动化与力学公差',
        page='resize',
        handler='ui.dialogs.mobilizer_dialogs:open_flexible_subassembly_dialog',
        keywords='柔性 刚性 flexible 子装配体 干涉 行程',
    ),
    ToolPluginSpec(
        id='gdt_dfa_audit',
        title='机加图 GD&T 公差一致性 & 螺栓扳手空间审查',
        short_label='GD&T 形位公差 & 扳手空间审查…',
        category='结构与公差',
        menu_group='⑤ 标准件活动化与力学公差',
        page='resize',
        handler='ui.dialogs.mechanics_tolerance_dialogs:open_gdt_dfa_audit_dialog',
        keywords='gdt 形位公差 基准 dfa 扳手 套筒 装不进去',
    ),
    ToolPluginSpec(
        id='beam_deflection',
        title='机架型材 / 滚筒轴挠度与弯曲强度校核',
        short_label='机架方管/滚筒轴挠度强度校核…',
        category='结构与公差',
        menu_group='⑤ 标准件活动化与力学公差',
        page='resize',
        handler='ui.dialogs.mechanics_tolerance_dialogs:open_beam_deflection_dialog',
        keywords='挠度 强度 方管 滚筒 刚度 变形 beam',
    ),
    ToolPluginSpec(
        id='iso_fit',
        title='轴孔配合公差速查 (GB/T 1800 / H7/g6)',
        short_label='轴孔配合公差查表 (GB/T 1800)…',
        category='结构与公差',
        menu_group='⑤ 标准件活动化与力学公差',
        page='resize',
        handler='ui.dialogs.mechanics_tolerance_dialogs:open_iso_fit_dialog',
        keywords='配合 公差 h7 g6 k6 轴承位 过渡 过盈 间隙',
    ),
    ToolPluginSpec(
        id='hole_stackup',
        title='孔位对齐 / 螺栓紧固件选配 / 间隙公差链',
        short_label='跨零件对接孔 & 1D 间隙公差链…',
        category='结构与公差',
        menu_group='⑤ 标准件活动化与力学公差',
        page='resize',
        handler='ui.dialogs.mechanics_tolerance_dialogs:open_clearance_stackup_dialog',
        keywords='孔位 同轴度 紧固件 螺栓 垫圈 公差链',
        pinned_on_page=True,
    ),

    # ---- ⑥ 报价·外协与质检交付 ----
    ToolPluginSpec(
        id='release_gate',
        title='放行总检红绿灯 & 机型历史踩坑防呆清单',
        short_label='放行总检红绿灯 & 防呆清单…',
        category='交付与放行',
        menu_group='⑥ 报价·外协与质检交付',
        page='delivery',
        handler='ui.dialogs.delivery_quality_dialogs:open_pre_release_gate_dialog',
        keywords='放行 红绿灯 门禁 踩坑 防呆 知识库 gate',
        pinned_on_page=True,
    ),
    ToolPluginSpec(
        id='machine_quote',
        title='整机总报价汇总（钣金 + 机架 + 历史价库）',
        short_label='整机成本与含税总报价汇总…',
        category='交付与报价',
        menu_group='⑥ 报价·外协与质检交付',
        page='delivery',
        handler='ui.dialogs.quote_logistics_dialogs:open_machine_quote_dialog',
        keywords='报价 成本 含税 外购单价 quote',
        pinned_on_page=True,
    ),
    ToolPluginSpec(
        id='price_catalog',
        title='管理本厂外购件历史采购价与供应商库',
        short_label='本厂外购件历史采购价库…',
        category='交付与报价',
        menu_group='⑥ 报价·外协与质检交付',
        page='delivery',
        handler='ui.dialogs.quote_logistics_dialogs:open_price_catalog_dialog',
        keywords='价格库 历史单价 供应商 catalog price',
    ),
    ToolPluginSpec(
        id='weldment_est',
        title='机架方管焊材重量 / 外表面积静电喷塑估算',
        short_label='机架焊材与静电喷塑面积估算…',
        category='交付与报价',
        menu_group='⑥ 报价·外协与质检交付',
        page='delivery',
        handler='ui.dialogs.quote_logistics_dialogs:open_weldment_estimator_dialog',
        keywords='焊材 焊丝 喷塑 面积 机架 方管',
    ),
    ToolPluginSpec(
        id='fai_balloon',
        title='工程图关键尺寸自动打气泡号 & FAI 首件检验表',
        short_label='工程图气泡号 & FAI 首件检验表…',
        category='质量检验',
        menu_group='⑥ 报价·外协与质检交付',
        page='delivery',
        handler='ui.dialogs.delivery_quality_dialogs:open_fai_balloon_dialog',
        keywords='气泡 首检 fai 检验表 excel 来料检验',
    ),
    ToolPluginSpec(
        id='bom_pdf_bundle',
        title='零散工程图按 BOM 序合订带书签 PDF（按图幅分包）',
        short_label='零散图按 BOM 序合订 PDF…',
        category='交付与打印',
        menu_group='⑥ 报价·外协与质检交付',
        page='delivery',
        handler='ui.dialogs.delivery_quality_dialogs:open_bom_pdf_bundle_dialog',
        keywords='合订 pdf 打印 书签 图幅 a3 a4 bom',
    ),
    ToolPluginSpec(
        id='customer_envelope',
        title='导出客户确认布局用「脱敏简化外廓 STEP」',
        short_label='导出客户脱敏简化外廓 STEP…',
        category='对外沟通',
        menu_group='⑥ 报价·外协与质检交付',
        page='delivery',
        handler='ui.dialogs.delivery_quality_dialogs:open_customer_envelope_dialog',
        keywords='脱敏 外廓 客户 step 保密 简化',
    ),
    ToolPluginSpec(
        id='batch_step_export',
        title='外协机加件 .STEP 按图号规范批量只读导出',
        short_label='外协机加 .STEP 按图号批量导出…',
        category='交付与外协',
        menu_group='⑥ 报价·外协与质检交付',
        page='delivery',
        handler='ui.dialogs.delivery_quality_dialogs:open_batch_step_export_dialog',
        keywords='外协 机加 step 批量导出 图号 cnc',
    ),
    ToolPluginSpec(
        id='batch_clean_dxf_dir',
        title='批量清理交付目录激光 DXF 重线并导出净化副本',
        short_label='交付目录 DXF 批量去重线净化…',
        category='交付与外协',
        menu_group='⑥ 报价·外协与质检交付',
        page='delivery',
        handler='ui.dialogs.delivery_quality_dialogs:open_batch_laser_clean_dialog',
        keywords='批量 dxf 净化 去重线 激光 清图',
    ),
    ToolPluginSpec(
        id='outsourcing_dispatch_html',
        title='生成带缩略图可打印「外协图文发包单 (HTML)」',
        short_label='生成外协图文发包单 (HTML)…',
        category='交付与外协',
        menu_group='⑥ 报价·外协与质检交付',
        page='delivery',
        handler='page:export_outsourcing_dispatch_action',
        keywords='外协 发包单 html 图文 打印',
    ),
    ToolPluginSpec(
        id='shipping_crate',
        title='设备分段发货拆解、木箱尺寸与货车/海运超限预警',
        short_label='分段发货木箱尺寸与超限预警…',
        category='物流发货',
        menu_group='⑥ 报价·外协与质检交付',
        page='delivery',
        handler='ui.dialogs.quote_logistics_dialogs:open_shipping_crate_dialog',
        keywords='发货 装箱 木箱 托盘 货车 集装箱 40hq 20gp 超宽 超高',
    ),
    ToolPluginSpec(
        id='release_signoff',
        title='工程师最终人工复核签认与 SHA-256 封存',
        short_label='工程师复核签认与 SHA-256 封存…',
        category='交付与放行',
        menu_group='⑥ 报价·外协与质检交付',
        page='delivery',
        handler='ui.dialogs.delivery_quality_dialogs:open_release_signoff_dialog',
        keywords='签认 封存 sha256 放行 审计',
        pinned_on_page=True,
    ),
)


_CUSTOM_TOOL_PLUGINS: list[ToolPluginSpec] = []


def _coerce_plugin_spec(raw: ToolPluginSpec | dict[str, Any]) -> ToolPluginSpec:
    if isinstance(raw, ToolPluginSpec):
        spec = raw
    elif isinstance(raw, dict):
        spec = ToolPluginSpec(
            id=str(raw.get('id') or '').strip(),
            title=str(raw.get('title') or '').strip(),
            short_label=str(raw.get('short_label') or raw.get('title') or '').strip(),
            category=str(raw.get('category') or '扩展工具').strip(),
            menu_group=str(raw.get('menu_group') or '⑦ 自定义扩展工具').strip(),
            page=str(raw.get('page') or 'home').strip(),
            handler=str(raw.get('handler') or raw.get('action') or '').strip(),
            keywords=str(raw.get('keywords') or raw.get('title') or '').strip(),
            pinned_on_page=bool(raw.get('pinned_on_page', False)),
            extra_pages=tuple(str(p).strip() for p in (raw.get('extra_pages') or ()) if str(p).strip()),
        )
    else:
        raise TypeError('插件描述必须是 ToolPluginSpec 或 dict')

    if not spec.id:
        raise ValueError('插件 id 不能为空')
    if not spec.title:
        raise ValueError(f'插件 {spec.id!r} 缺少 title')
    if spec.page not in VALID_PLUGIN_PAGES:
        raise ValueError(f'插件 {spec.id!r} 的 page={spec.page!r} 无效，必须是 {sorted(VALID_PLUGIN_PAGES)} 之一')
    for extra_p in spec.extra_pages:
        if extra_p not in VALID_PLUGIN_PAGES:
            raise ValueError(f'插件 {spec.id!r} 的 extra_pages 包含无效页面 {extra_p!r}')
    if not spec.handler or (
        spec.handler != 'focus_page'
        and ':' not in spec.handler
    ):
        raise ValueError(f'插件 {spec.id!r} 的 handler={spec.handler!r} 格式无效')
    return spec


def register_tool_plugin(raw_spec: ToolPluginSpec | dict[str, Any], *, replace: bool = False) -> ToolPluginSpec:
    """动态注册自定义工程工具插件，立即对 Ctrl+K 面板与工具箱菜单生效。"""
    spec = _coerce_plugin_spec(raw_spec)
    if any(b.id == spec.id for b in BUILTIN_TOOL_PLUGINS):
        raise ValueError(f'不允许覆盖内置核心插件 ID：{spec.id!r}')
    existing_idx = next((i for i, p in enumerate(_CUSTOM_TOOL_PLUGINS) if p.id == spec.id), None)
    if existing_idx is not None:
        if not replace:
            raise ValueError(f'重复的自定义插件 ID：{spec.id!r}')
        _CUSTOM_TOOL_PLUGINS[existing_idx] = spec
    else:
        _CUSTOM_TOOL_PLUGINS.append(spec)
    return spec


def unregister_tool_plugin(plugin_id: str) -> bool:
    """注销一个动态注册的自定义插件。"""
    for idx, item in enumerate(_CUSTOM_TOOL_PLUGINS):
        if item.id == plugin_id:
            _CUSTOM_TOOL_PLUGINS.pop(idx)
            return True
    return False


def reset_custom_tool_plugins() -> None:
    """清空所有动态注册的自定义插件（主要用于测试隔离）。"""
    _CUSTOM_TOOL_PLUGINS.clear()


def list_tool_plugins(
    *,
    page: str | None = None,
    category: str | None = None,
    menu_group: str | None = None,
) -> list[ToolPluginSpec]:
    """返回全部已注册工程插件列表，支持按页面、分类或菜单分组过滤。"""
    pool: list[ToolPluginSpec] = [*BUILTIN_TOOL_PLUGINS, *_CUSTOM_TOOL_PLUGINS]
    out: list[ToolPluginSpec] = []
    for sp in pool:
        if page is not None and sp.page != page and page not in sp.extra_pages:
            continue
        if category is not None and sp.category != category:
            continue
        if menu_group is not None and sp.menu_group != menu_group:
            continue
        out.append(sp)
    return out


def list_menu_groups() -> list[str]:
    """按注册顺序列出去重后的菜单大类分组。"""
    seen: set[str] = set()
    groups: list[str] = []
    for sp in list_tool_plugins():
        if sp.menu_group not in seen:
            seen.add(sp.menu_group)
            groups.append(sp.menu_group)
    return groups


def get_tool_plugin(plugin_id: str) -> ToolPluginSpec | None:
    """按 ID 检索插件描述符。"""
    for sp in list_tool_plugins():
        if sp.id == plugin_id:
            return sp
    return None


def resolve_plugin_callable(handler: str) -> Callable[..., Any] | None:
    """若 handler 为 `<module>:<callable>`，按需懒加载并返回对应可调用对象。"""
    if handler == 'focus_page' or handler.startswith(('workbench:', 'page:')):
        return None
    if ':' not in handler:
        return None
    mod_name, attr_name = handler.split(':', 1)
    module = importlib.import_module(mod_name.strip())
    fn = getattr(module, attr_name.strip(), None)
    if not callable(fn):
        raise AttributeError(f'插件处理器不可调用：{handler!r}')
    return fn


def invoke_tool_plugin_on_page(page_obj: Any, plugin_id: str, **kwargs: Any) -> Any:
    """在已知目标页实例上执行当前页注册的插件（当工作台引用不可用时兜底使用）。"""
    spec = get_tool_plugin(plugin_id)
    if spec is None:
        raise ValueError(f'未注册的插件 ID：{plugin_id!r}')
    handler = spec.handler
    if handler == 'focus_page':
        return page_obj
    if handler.startswith('page:'):
        method_name = handler.split(':', 1)[1]
        fn = getattr(page_obj, method_name, None)
        if fn is None:
            raise AttributeError(f"页面缺少方法：{method_name}")
        return fn(**kwargs)
    if handler.startswith('workbench:'):
        method_name = handler.split(':', 1)[1]
        wb = getattr(getattr(page_obj, 'ctx', None), 'workbench', None)
        if wb is not None and hasattr(wb, method_name):
            return getattr(wb, method_name)(**kwargs)
        fn = getattr(page_obj, method_name, None)
        if callable(fn):
            return fn(**kwargs)
        if plugin_id == 'accessory_finder':
            from ui.dialogs.accessory_finder_dialog import open_accessory_finder_dialog

            return open_accessory_finder_dialog(page_obj, **kwargs)
        raise ValueError(f'插件 {plugin_id!r} 需要工作台上下文：{handler!r}')
    fn = resolve_plugin_callable(handler)
    if fn is not None:
        return fn(page_obj, **kwargs)
    raise ValueError(f'插件 {plugin_id!r} 不能直接在单页实例上执行：{handler!r}')


def invoke_tool_plugin(workbench: Any, plugin_id: str, **kwargs: Any) -> Any:
    """通过工作台上下文统一路由执行任意已注册插件（切换目标页 + 懒加载弹窗或调用方法）。"""
    spec = get_tool_plugin(plugin_id)
    if spec is None:
        raise ValueError(f'未注册的插件 ID：{plugin_id!r}')
    handler = spec.handler
    if handler.startswith('workbench:'):
        method_name = handler.split(':', 1)[1]
        fn = getattr(workbench, method_name, None)
        if fn is None:
            raise AttributeError(f'工作台缺少方法：{method_name}')
        return fn(**kwargs)

    page_obj = workbench.switch_page(spec.page)
    if handler == 'focus_page':
        return page_obj
    if handler.startswith('page:'):
        method_name = handler.split(':', 1)[1]
        fn = getattr(page_obj, method_name, None)
        if fn is None:
            raise AttributeError(f"页面 {spec.page} 缺少方法：{method_name}")
        return fn(**kwargs)

    fn = resolve_plugin_callable(handler)
    if fn is not None:
        target = workbench if spec.page == 'home' else page_obj
        return fn(target, **kwargs)

    # 兼容直接写页面方法名的情况
    fn = getattr(page_obj, handler, None)
    if fn is None:
        raise AttributeError(f"页面 {spec.page} 缺少方法：{handler}")
    return fn(**kwargs)
