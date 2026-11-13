# 矩形平板与孔阵列原生方程改型

当前为SW2025实机验证的受限能力，生产批准仍为false。只适用于无折弯的轴向矩形平板、单个精确圆孔矩形阵列；混合孔槽、近似孔组、非矩形轮廓和无法唯一映射的阵列尺寸继续走普通建模，不自动套用方程。二维源单位、板厚及线条分类必须先通过审核。等孔距导致原生尺寸映射歧义时拒绝，不猜D1/D2等编号。

两种规则都保持孔数、孔径和左/下孔心边距，固定板件的模型XY左下角：
- preserve_edge_margins：同时保持右/上孔心边距，改变孔距。
- fixed_pitch：孔距保持不变，右/上边距随板尺寸变化；缩小时孔越界则拒绝。

模型以原生矩形、驱动尺寸和原生线性阵列构建，创建方程后执行ForceRebuild3(False)。只改PlateWidth和PlateHeight，再核对实际实体边界、孔数、孔心及半径。方程表中的四边距是源图工艺约束，不是本轮开放的独立改型参数。方程审核只允许保存时引号外空格变化，数值和引用改变必须重新审核。失败会尝试恢复原方程并复核几何；恢复未核实则失败，不能发布。

原生写入要求现有任务STA、已证明归属的应用及登记的文档。创建新目录和新的variant.SLDPRT，不覆盖原图或baseline.SLDPRT。保存重开后再次核对实体与方程，导出纯下料cutting.DXF并另附尺寸与工艺说明TXT。工作日志复用runtime/logs下的WorkJournal。

命令入口（默认只预览，不启动SW）：

```powershell
python -B -X utf8 work/resize_plate.py "C:\图纸\四孔板.dxf" --profile 1 --thickness 2 --width 160 --height 80 --policy preserve_edge_margins
```

执行时另外提供 `--live --sw-exe "实际SLDWORKS.exe路径" --out "新的隔离输出目录"`。固定孔距用 `--policy fixed_pitch`。不明确单位的源图须经人工核对后再提供 `--confirm-unitless-mm`。

共用入口：`plate_variant.prepare_plate_variant` 和 `plate_variant.generate_plate_variant`。图形界面的专用改型表单尚未接入；独立API/CLI已可调用，普通CAD转钣金入口保持原逻辑。

实机样件100×60mm、四孔Φ4、边距10mm，改成160×80mm：保持边距模式孔距140×60mm；固定孔距模式仍为80×40mm。两者完成保存重开、方程持久化、实体孔位、DXF数值比例及源图/基准模型哈希检查。材料、正式图号、公差及机械验收仍待确认。本能力不覆盖折弯件、整机装配与生产工程图验收。
