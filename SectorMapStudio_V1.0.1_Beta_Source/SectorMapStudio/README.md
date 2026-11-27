# Sector Map Studio V0.2

ChatGPT提供技术支持，本文档由AI编写

在 QGIS Python Console 执行（先完全退出旧 QGIS 窗口并重新启动）：

```python
import sys
from pathlib import Path
sys.path.insert(0, str(Path.home() / 'Downloads/SectorMapStudio'))
import main
sms = main.launch()
```
Windows 将路径改为实际解压目录。Qt5/Qt6 枚举兼容沿用 V0.1.1。

## 操作
顶部窗口内工具栏选择航点、连线、扇区、圆形或文字。右侧编辑器输入名称及坐标，每行一个点；也可以点击地图追加坐标。航线及扇区可引用已有航点名称（复制坐标，不动态关联）。点击应用/创建提交。选择对象工具可点击地图选中对象并进入编辑；也可双击左侧图层。编辑后点击应用。圆形半径使用 NM。颜色、字体、线宽及虚线在右侧设置。底图配色、保存、打开和导出均有按钮。

测试扇区坐标：
```
N313000 E1180000
N330000 E1210000
N293000 E1230000
N283000 E1190000
```
支持十进制度、紧凑航空格式、度分秒、度分及 SCT 点格式。默认优先使用系统安装的思源黑体。旧版工程格式保留。

限制：未在 QGIS 实机验证；地图为低分辨率 Natural Earth，WGS84 平面显示；暂未实现拖动顶点、撤销重做、表格、卫星底图、独立安装包。坐标预览与导出仍需实机测试。仅供模拟飞行使用。

## V0.3
左侧绘图工具、顶部工程工具、右侧坐标表格与图层。坐标表支持逐行编辑、增删、排序及批量粘贴。应用后进入选择模式。撤销/重做覆盖创建、应用修改、删除及排序，不覆盖底图、可见性和旧菜单属性修改。工具按钮上的字母为预留提示，尚未绑定快捷键。独立入口 main.py 仍需可用的 PyQGIS Python 环境；推荐继续通过 QGIS 控制台启动。未进行 GUI 实机测试。

## V0.4
普通线条与航路分离；航路名称沿线标注。扇区、圆形支持独立填充与描边透明度。坐标表第三列为可选独立文字；批量格式 `31.5,118 | 移交点`。选择文字后点击地图可重新定位，应用保存。右键地图可开始绘图或复制坐标。地图焦点下 Enter 完成、Esc 退出、Backspace 删除末点。吸附已有航点及普通几何顶点（复制坐标，非动态引用）。旧工程 line 类型保持普通线条。尚未进行 QGIS GUI 实测；拖动控制柄、动态引用、实时样式预览尚未实现。

## V0.6
新增吸附开关、Alt 临时关闭吸附、航点大小、航路关联、拖动编辑、批量导入入口。未进行 QGIS GUI 实机测试。

## V0.7 地理数据
新增独立地理图层面板、矢量/栅格导入、属性筛选、颜色/线宽/透明度、排序、来源备注、工程保存恢复及 GDAL 晕渲/等高线入口。数据需自行提供并确认授权；内置世界概览不是中国合规底图。地理数据路径为外部引用。GDAL 功能需要 QGIS Processing，晕渲比例为近似值，精确分析请使用适当的米制投影 DEM。未进行 QGIS GUI 实机测试。航空文字分组尚未重构。

## V0.8
- Corrected layer move direction and top-to-bottom render order; blocked list signals during reordering.
- Resume existing line/airway from either endpoint using layer context menu. Enter/Esc commits valid paths; Backspace removes last draft vertex. Temporary pan retains draft.
- Added line style selector. Professional map manifest loader supports authorized local vector/raster layers. No professional China dataset is bundled; existing world overview is not a compliance-certified map.
- QGIS GUI runtime testing remains necessary.


V0.10: 内置概览数据拓扑拆分：陆地、共享国界、外部海岸线独立渲染。沿用旧版 Natural Earth 低精度数据，不代表中国官方审图成果；不得作为真实航行或正式合规地图。内陆湖泊及争议边界未独立核验。


V0.11: ChinaGeoJson province polygons merged for China reference land; provincial boundaries displayed. Coast and land border classification is approximate (proximity to coarse foreign land), not authoritative. Source CRS unverified; not for navigation or official publication. Original archive included for local use; city/county files not automatically loaded. Upstream data redistribution rights not verified.


## V0.12
默认隐藏省界，可在专业地图菜单开启。工程保存省界显示状态。市县边界及地理标注仍未接入默认渲染。

V0.14: 中国几何及原有中国边界线优先保留；境外使用用户提供的区域数据，边界附近保留旧陆地以缓解缝隙。非审图数据，边界分类和跨源接缝仍需核验。俄罗斯未包含在新增数据中。

V0.17.1: Provincial exterior rings recovered from original province source polygons, clipped to national interior (0.025 degree margin). Approximate classification; near-border province segments may be shortened, duplicate near-coincident lines may remain. Not official map data.

V0.17.2: Recover detailed China-Russia segments using world reference (0.55 degree matching tolerance); remove exact border/coast overlaps. Approximate, not officially verified.

V0.17.3: 水体名称；局部内陆海岸线清理 (72–99E,26–37N)，中国原始边界恢复及近邻端点匹配。非官方核验。

V0.17.7: conservative parallel duplicate screening, 0.12 degree tolerance; removed 19 segments; not a topology or official boundary validation.

## V1.0 Beta
Public test build. Simulation only. QGIS runtime testing pending.

## V1.0.1 Beta — 圆弧采样修订
圆弧窗口支持固定间隔（默认 0.25°，可输入 5°）及自动采样（平面弦高近似，0.01°–5°）。固定间隔最后一段可以更短，精确保留终点。WGS84 正算生成坐标。新圆弧在图层右键「圆弧参数与采样」可重新设置；直接修改几何后转为普通路径，避免旧参数覆盖编辑。旧圆弧仍作为普通路径。跨日期变更线暂不支持。未进行 QGIS GUI 实测。
