# 本厂钣金工艺与CAD回导

用户于2026-11-12确认：内圆角R1、90°、每道折弯，中心折弯线。

| 板厚mm | 每弯扣除BD mm | BA交叉核对mm | 近似K（仅核对） |
|---|---|---|---|
| 2 | 3.3 | 2.7 | 0.36 |
| 3 | 5.0 | 3.0 | 0.30 |
| 4 | 6.8 | 3.2 | 0.26 |

唯一配置为 `config/factory_bend_rules.json`。材料牌号未提供，不自动赋为Q235等牌号。表外板厚、半径或角度不外推；明确填写高级K时仍可使用原有K模式。界面K留空默认查询本厂表，单件审核任务绑定表内容，表改变后需重审；批处理按每件查询，续跑指纹包含扣除表选择。

原生写入 `CustomBendAllowance.Type=4` 与以米计的 `BendDeduction`；等效K仅供预览，不替代BD。P0重开验收检查扣除类型和值、中心折弯位置。本机SW2025实测：创建接口中心线位置值0，特征数据PositionType读回4。旧创建值1读回材料在内，创建值4被拒绝；已纠正旧代码和相应错误测试，不能混用创建与读回枚举。

已有CAD下料外轮廓属于展开毛坯，不能再从轮廓长度减一次BD。只有从折叠外尺寸求展开长时，才按相应尺寸基准计算扣除。固定扣除变化可能改变折后尺寸，不能宣称同一毛坯改扣除后展开必然变长。

交付目标：DXF展开下料文件，另附尺寸和说明。下料导出使用 `IPartDoc.ExportToDWG2`，选项1仅平板几何；参考文件使用选项5包含折弯线。两者都不额外包含任意草图或隐藏边。不使用不支持Automation的IExportToDWG2指针接口，不在失败时偷偷退回内容不明确的旧导出。

`sheet_cad_delivery.audit_cutting_dxf` 读取实体类型、单位及外形范围，与明确给出的原生尺寸核对数值比例。该检查不代替完整切割拓扑、图号、公差、材料和人工工程验收。未提供原生尺寸时不宣称1:1已验证。`bend_reference`不能当作纯切割文件交给机床。

原生阵列试验入口：`work/native_hole_pattern_trial.py`。仅生成隔离合成种子件，在独占会话中创建、修改、保存重开原生阵列，核对孔位并导出两种DXF。共用生成器现已对独立矩形板的精确规则直排孔、矩形孔组创建种子切除及原生阵列，单件和批量入口复用该路径。混合孔径和非圆开口仍分别保留。识别允许的近似拟合不会用于移动实际孔位，表外方向/非矩形板/不规则组仍按原孔切除；CAD直接导入路径保留原导入几何。创建证据和保存重开证据分开，P0阶段必须核对原生阵列特征名、数量和间距。板件长宽与阵列边距的原生方程联动仍需后续接入。

共用主流程实机试验：`work/native_integrated_holes_trial.py`，只使用新建的完整孔组DXF，不修改客户图纸。

官方资料：

- [草图折弯与中心折弯线、自定义折弯扣除](https://help.solidworks.com/2025/english/SolidWorks/sldworks/hidd_sheet_metal_dve_3d_bend.htm)
- [从钣金零件直接导出DXF/DWG及折弯方向分层](https://help.solidworks.com/2025/english/SolidWorks/sldworks/c_Exporting_to_DXF_or_DWG_Files.htm)
- [ExportToDWG2 Automation参数与位掩码](https://help.solidworks.com/2022/english/api/sldworksapi/solidworks.interop.sldworks~solidworks.interop.sldworks.ipartdoc~exporttodwg2.html)
- [原生线性阵列数量、间距及参数接口](https://help.solidworks.com/2024/english/api/sldworksapi/solidworks.interop.sldworks~solidworks.interop.sldworks.ifeaturemanager~featurelinearpattern4.html)

安装包、第二台电脑和生产发布按用户要求暂缓。生产批准保持false，实机结果以本轮实际报告为准。
