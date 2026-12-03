import os, sys, json, math, re, uuid, copy
from pathlib import Path
from qgis.core import *
from qgis.gui import QgsMapCanvas, QgsMapToolPan, QgsMapToolZoom, QgsMapToolEmitPoint, QgsRubberBand
from qgis.PyQt import sip
from qgis.PyQt.QtCore import Qt, QVariant, QSize, QSizeF, QObject, QEvent, QPoint, QTimer, QSettings, QEventLoop
from qgis.PyQt.QtGui import QColor, QFont, QFontDatabase, QIcon, QPixmap, QPainter, QPen, QCursor, QFontMetricsF
from qgis.PyQt.QtWidgets import *
try:
    from . import diagnostics as diag
except ImportError:
    import diagnostics as diag
ROOT=Path(__file__).resolve().parent
SYMBOLS=[('VOR', '甚高频全向信标', '导航设施'), ('VOR-DME', '全向信标测距仪', '导航设施'), ('DME', '测距仪', '导航设施'), ('NDB', '无方向信标', '导航设施'), ('NDB-DME', '无方向信标测距仪', '导航设施'), ('TACAN', '塔康', '导航设施'), ('VORTAC', '全向信标塔康', '导航设施'), ('FIX', '非强制报告点', '报告点'), ('COMP-FIX', '强制报告点', '报告点'), ('RNAV', '区域导航航点', '报告点'), ('FLYOVER', '飞越航点', '报告点'), ('HELIPORT', '直升机场', '机场设施'), ('SEAPLANE', '水上机场', '机场设施'), ('HOLD', '等待航线示意', '飞行程序'), ('ILS', '航向台示意', '飞行程序'), ('TRANSFER', '单向箭头', '其他'), ('TRANSFER-BOTH', '双向箭头', '其他'), ('OBST', '障碍物示意', '地形障碍'), ('PEAK', '山峰示意', '地形障碍')]

def arc_bearings(start, end, step):
    """Fixed angular increments, with exact final bearing (clockwise)."""
    if not all(math.isfinite(v) for v in (start,end,step)) or not .01 <= step <= 360:
        raise ValueError('采样间隔无效')
    sweep=(end-start)%360 or 360
    n=math.ceil(sweep/step)
    return [start+i*step for i in range(n)]+[start+sweep]

def arc_auto_step(radius_nm, error_m):
    # Planar sagitta estimate; not a certified ellipsoidal error bound.
    r=radius_nm*1852
    return max(.01,min(5.,math.degrees(4*math.asin(math.sqrt(min(1.,error_m/(2*r)))))))

def arc_geometry_key(coords):
    import hashlib
    return hashlib.sha256(json.dumps(coords,separators=(',',':')).encode()).hexdigest()

def pen_offsets(h):
    return (list(h[:2]), list(h[2:4]) if len(h)==4 else [-h[0],-h[1]])

def pen_controls(left,right):
    a,h=left; b,j=right; out,_=pen_offsets(h); _,inc=pen_offsets(j)
    return [a,[a[k]+out[k] for k in range(2)],[b[k]+inc[k] for k in range(2)],b]

def pen_split(c,t):
    def mix(a,b):return [(1-t)*a[k]+t*b[k] for k in range(2)]
    a,b,d,e=c; f,g,h=mix(a,b),mix(b,d),mix(d,e); i,j=mix(f,g),mix(g,h); m=mix(i,j)
    return [a,f,i,m],[m,j,h,e]

def pen_nearest(c,q):
    def cost(t):
        v=pen_split(c,t)[0][-1]; return sum((v[k]-q[k])**2 for k in range(2))
    n=96; values=[cost(i/n) for i in range(n+1)]; candidates=[(values[0],0),(values[-1],1)]
    for i in range(1,n):
        if values[i]<=values[i-1] and values[i]<=values[i+1]:
            lo,hi=(i-1)/n,(i+1)/n
            for _ in range(40):
                a=(2*lo+hi)/3; b=(lo+2*hi)/3
                if cost(a)<cost(b):hi=b
                else:lo=a
            t=(lo+hi)/2; candidates.append((cost(t),t))
    dist,t=min(candidates); return math.sqrt(dist),t

def pen_insert(nodes,j,t,closed=False):
    nodes=copy.deepcopy(nodes); a,h=nodes[j]; b,k=nodes[j+1]; out,inc=pen_offsets(h); out2,inc2=pen_offsets(k)
    l,r=pen_split(pen_controls(nodes[j],nodes[j+1]),t); m=l[-1]
    def sub(a,b):return [a[k]-b[k] for k in range(2)]
    nodes[j]=(a,sub(l[1],a)+inc); nodes[j+1]=(b,out2+sub(r[2],b)); nodes.insert(j+1,(m,sub(r[1],m)+sub(l[2],m)))
    if closed:
        out,_=pen_offsets(nodes[0][1]); _,inc=pen_offsets(nodes[-1][1]); nodes[0]=(nodes[0][0],out+inc); nodes[-1]=copy.deepcopy(nodes[0])
    return nodes

def enum(owner, group, name):
    scope = getattr(owner, group, None)
    if scope is not None and hasattr(scope, name):
        return getattr(scope, name)
    return getattr(owner, name)

LEFT = enum(Qt, 'DockWidgetArea', 'LeftDockWidgetArea')
RIGHT = enum(Qt, 'DockWidgetArea', 'RightDockWidgetArea')
CHECKABLE = enum(Qt, 'ItemFlag', 'ItemIsUserCheckable')
CHECKED = enum(Qt, 'CheckState', 'Checked')
UNCHECKED = enum(Qt, 'CheckState', 'Unchecked')
POLYGON = enum(Qgis, 'GeometryType', 'Polygon') if hasattr(Qgis, 'GeometryType') else QgsWkbTypes.PolygonGeometry
EXPORT_SUCCESS = enum(QgsLayoutExporter, 'ExportResult', 'Success')

def default_font(size):
    try:
        families = QFontDatabase.families()
    except TypeError:
        families = QFontDatabase().families()
    # Qt5 exposes families as an instance method.
    return QFont(next((f for f in ('Source Han Sans SC', 'Source Han Sans CN', '思源黑体', 'Noto Sans CJK SC') if f in families), 'Arial'), size)


def rgba(value,percent):
    c=QColor(value); return f'{c.red()},{c.green()},{c.blue()},{round(255*percent/100)}'

def coordinate(s):
    s=s.strip().upper(); sign=-1 if 'S' in s or 'W' in s or s.startswith('-') else 1
    nums=re.findall(r'\d+(?:\.\d+)?',s)
    if not 1<=len(nums)<=3: raise ValueError('坐标格式错误')
    a=list(map(float,nums))
    if any(v>=60 for v in a[1:]): raise ValueError('分秒必须小于60')
    return sign*sum(v/60**i for i,v in enumerate(a))

class ColorWheel(QWidget):
    def __init__(self,picker):
        super().__init__(); self.picker=picker; self.setFixedSize(150,150); self.image=QPixmap(150,150); self.image.fill(enum(Qt,'GlobalColor','transparent')); p=QPainter(self.image)
        for y in range(150):
            for x in range(150):
                dx=x-75; dy=y-75; r=math.hypot(dx,dy)/73
                if r<=1:p.setPen(QColor.fromHsvF((math.atan2(dy,dx)/(2*math.pi))%1,r,1)); p.drawPoint(x,y)
        p.end()
    def paintEvent(self,event):
        p=QPainter(self); p.drawPixmap(0,0,self.image); p.end()
    def mousePressEvent(self,event):self.pick(event)
    def mouseMoveEvent(self,event):
        if event.buttons() & enum(Qt,'MouseButton','LeftButton'):self.pick(event)
    def pick(self,event):
        q=event.position() if hasattr(event,'position') else event.pos(); x=q.x()-75; y=q.y()-75; old=self.picker.currentColor(); self.picker.setCurrentColor(QColor.fromHsvF((math.atan2(y,x)/(2*math.pi))%1,min(1,math.hypot(x,y)/73),max(.05,old.valueF()),old.alphaF()))

class Navigation(QObject):
    """Shared navigation for editor and region picker; never changes map tool."""
    def __init__(self, canvas, pan_tool):
        super().__init__(canvas)
        self.canvas=canvas; self.viewport=canvas.viewport(); self.pan_tool=pan_tool; self.space=False; self.origin=None; self.button=None
        canvas.setFocusPolicy(enum(Qt,'FocusPolicy','StrongFocus'))
        canvas.installEventFilter(self); self.viewport.installEventFilter(self)
        canvas.setCachingEnabled(True)
        self.timer=QTimer(self); self.timer.setSingleShot(True); self.timer.timeout.connect(self.flush_zoom)
        self.zoom_extent=None
        self.owner=None; self.settings=QSettings("SectorMapStudio","Navigation")
        self.pan_timer=QTimer(self); self.pan_timer.setSingleShot(True); self.pan_timer.timeout.connect(canvas.refresh)
    def detach(self):
        self.timer.stop(); self.pan_timer.stop(); self.zoom_extent=None
        for obj in (self.viewport,self.canvas):
            if obj is not None and not sip.isdeleted(obj):obj.removeEventFilter(self)
        self.canvas=None; self.viewport=None; self.origin=None; self.button=None
    def flush_zoom(self):
        if self.canvas is None or sip.isdeleted(self.canvas):return
        if self.zoom_extent is not None:
            e=self.zoom_extent; self.zoom_extent=None; self.canvas.setExtent(self.constrain(e)); self.canvas.refresh()
    def constrain(self,e):
        r=getattr(self.owner,'region',None)
        if not r or QApplication.keyboardModifiers() & enum(Qt,'KeyboardModifier','AltModifier'):return e
        a,b,c,d=r; m=float(self.settings.value('margin',20))/100
        w,h=e.width(),e.height(); maxw=(c-a)*(1+2*m); maxh=(d-b)*(1+2*m)
        factor=min(1,max(maxw/w,maxh/h)); w*=factor; h*=factor
        x=e.center().x(); y=e.center().y()
        x=min(c+(c-a)*m,max(a-(c-a)*m,x)); y=min(d+(d-b)*m,max(b-(d-b)*m,y))
        return QgsRectangle(x-w/2,y-h/2,x+w/2,y+h/2)
    def eventFilter(self,obj,event):
        c=self.canvas
        if c is None or sip.isdeleted(c) or self.viewport is None or sip.isdeleted(self.viewport):return False
        t=event.type(); E=lambda n:enum(QEvent,'Type',n)
        if t in (E('KeyPress'),E('KeyRelease')) and event.key()==enum(Qt,'Key','Key_Space'):
            if not event.isAutoRepeat():self.space=t==E('KeyPress')
            return True
        if t==E('FocusOut'):
            self.space=False
        if obj is not self.viewport:return False
        if t==E('Wheel'):
            if getattr(self.owner,'mode',None)=='chart_place' and not event.modifiers() & enum(Qt,'KeyboardModifier','ControlModifier'):return False
            dy=event.angleDelta().y()
            if not dy:dy=event.pixelDelta().y()*3
            if not dy:return True
            p=event.position() if hasattr(event,'position') else event.pos()
            e=self.zoom_extent or c.extent(); fx=p.x()/max(1,c.viewport().width()); fy=p.y()/max(1,c.viewport().height())
            x=e.xMinimum()+fx*e.width(); y=e.yMaximum()-fy*e.height()
            factor=math.exp(max(-1.0,min(1.0,-dy/120.0*0.18*float(self.settings.value("zoom",35))/100)))
            if 0.00001 < e.width()*factor < 720:
                self.zoom_extent=QgsRectangle(x+(e.xMinimum()-x)*factor,y+(e.yMinimum()-y)*factor,x+(e.xMaximum()-x)*factor,y+(e.yMaximum()-y)*factor)
                if not self.timer.isActive():self.timer.start(24)
            return True
        if t==E('MouseButtonPress'):
            b=event.button(); left=enum(Qt,'MouseButton','LeftButton'); middle=enum(Qt,'MouseButton','MiddleButton')
            if b==middle or (b==enum(Qt,'MouseButton','RightButton') and getattr(self.owner,'mode',None)=='chart_place') or (b==left and (self.space or c.mapTool()==self.pan_tool)):
                self.timer.stop(); self.flush_zoom(); c.setFocus(); self.origin=event.pos(); self.button=b; self.native_pan=False; self.native_pan and c.panActionStart(event.pos())
                c.viewport().setCursor(enum(Qt,'CursorShape','ClosedHandCursor')); return True
        if self.origin is not None:
            if t==E('MouseMove'):
                if self.native_pan:c.panAction(event)
                else:
                    p=event.pos(); delta=p-self.origin; self.origin=p; e=c.extent(); u=c.mapUnitsPerPixel()*float(self.settings.value("pan",100))/100; c.setExtent(self.constrain(QgsRectangle(e.xMinimum()-delta.x()*u,e.yMinimum()+delta.y()*u,e.xMaximum()-delta.x()*u,e.yMaximum()+delta.y()*u))); c.refresh()
                return True
            if t==E('MouseButtonRelease') and event.button()==self.button:
                self.pan_timer.stop(); self.native_pan and c.panActionEnd(event.pos()); c.refresh(); self.origin=None; self.button=None; c.viewport().unsetCursor(); return True
            if t in (E('MouseButtonPress'),E('MouseButtonRelease'),E('MouseButtonDblClick')):return True
        return False

class Window(QMainWindow):
    def __init__(self):
        super().__init__(); self.start_diagnostics(); self.setWindowTitle('Sector Map Studio V1.0.2 Beta'); self.resize(1300,850)
        self.default_scale=1.0; self.region=None; self.project_name="未命名地图"; self.project=QgsProject(); self.canvas=QgsMapCanvas(); self.setCentralWidget(self.canvas)
        self.canvas.setMouseTracking(True); self.canvas.viewport().setMouseTracking(True)
        self.canvas.setDestinationCrs(QgsCoordinateReferenceSystem('EPSG:4326'))
        self.canvas.setCanvasColor(QColor('#dfeaf2')); self.items=[]; self.land='#f5f3ea'; self.border='#a0a9af'; self.sea='#dfeaf2'
        self.basepath=str(ROOT/'data/world.geojson'); self.base=None; self.base_lines=[]; self.show_province=False; self.coast_color="#879da9"; self.geo=[]; self.base_visible=[True,True,False,True,True,True]; self.mark_color=self.border
        self._refresh_timer=QTimer(self); self._refresh_timer.setSingleShot(True); self._refresh_timer.timeout.connect(self.flush_refresh); self._refresh_active=False; self._tree_signature=None; self._render_refs=[]
        self.list=QListWidget(); self.list.itemChanged.connect(self.queue_refresh); self.list.currentRowChanged.connect(self.selection)
        dock=QDockWidget('图层',self); dock.setWidget(self.list); self.addDockWidget(LEFT,dock)
        self.info=QLabel('选择对象以查看属性'); self.info.setWordWrap(True); self.info.setMargin(12)
        dock=QDockWidget('属性',self); dock.setWidget(self.info); self.addDockWidget(RIGHT,dock); dock.hide()
        self.pan=QgsMapToolPan(self.canvas); self.zoom=QgsMapToolZoom(self.canvas,False); self.click=QgsMapToolEmitPoint(self.canvas); self.click.canvasClicked.connect(self.clicked)
        self.canvas.setMapTool(self.pan); self.mode=None; self.pending=[]
        bar=self.addToolBar('地图工具'); bar.setMovable(False)
        for name,fn in [('拖动',lambda:self.canvas.setMapTool(self.pan)),('框选缩放',lambda:self.canvas.setMapTool(self.zoom)),('范围',self.extent_dialog),('航点',self.start_waypoint),('连线',lambda:self.start_draw('line')),('扇区',lambda:self.start_draw('polygon')),('圆形',lambda:self.start_draw('circle')),('文字',lambda:self.start_draw('text')),('删除',self.delete)]: bar.addAction(name,fn)
        for title,actions in [('文件',[('打开工程',self.load),('保存工程',self.save),('导出 PNG / SVG / PDF',self.export)]),('底图',[('导入矢量底图',self.import_base),('陆地颜色',lambda:self.basecolor('land')),('水体颜色',lambda:self.basecolor('sea')),('陆地国境线颜色',lambda:self.basecolor('border')),('海岸线颜色',lambda:self.basecolor('coast_color'))]),('编辑',[('修改选中对象样式',self.edit),('上移图层',lambda:self.move(-1)),('下移图层',lambda:self.move(1)),('删除选中对象',self.delete)])]:
            menu=self.menuBar().addMenu(title)
            for name,fn in actions: menu.addAction(name,fn)
        self.menuBar().addMenu("诊断").addAction("打开崩溃日志目录", self.open_diagnostics)
        self.setup_editor(); self.setup_studio(); self.improve_workspace(); self.load_base(); self.canvas.setExtent(QgsRectangle(73,15,136,54)); self.refresh()
        self.region_mask=QgsRubberBand(self.canvas,POLYGON); self.region_mask.setColor(QColor(45,52,60,110)); self.region_mask.setWidth(0); self.canvas.extentsChanged.connect(self.update_region_mask); self.canvas.extentsChanged.connect(self.close_inline_chart)
        self.canvas.xyCoordinates.connect(lambda p:self.statusBar().showMessage(f'WGS84  {p.y():.6f}, {p.x():.6f}') if self.mode not in ('chart_place','coordinate_pick','pen','chart_pick') else None)
    def start_diagnostics(self):
        from qgis.PyQt.QtCore import QT_VERSION_STR, PYQT_VERSION_STR
        self.diagnostic_path = diag.start(QgsApplication.qgisSettingsDirPath())
        diag.note('environment', Qgis.QGIS_VERSION, QT_VERSION_STR, PYQT_VERSION_STR)
    def open_diagnostics(self):
        from qgis.PyQt.QtCore import QUrl
        from qgis.PyQt.QtGui import QDesktopServices
        if self.diagnostic_path and self.diagnostic_path.is_file():
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.diagnostic_path.parent)))
        else: QMessageBox.warning(self, '诊断', '日志文件不可用，请检查目录写入权限。')
    def setup_editor(self):
        self.draw_kind='point'; self.edit_index=None; self.draw_color='#315c91'; self.draw_fill='#ffffff'
        self.preview=QgsRubberBand(self.canvas,POLYGON)
        self.preview.setColor(QColor('#315c91')); self.preview.setWidth(2)
        panel=QWidget(); form=QVBoxLayout(panel)
        self.tool_label=QLabel('对象属性'); form.addWidget(self.tool_label)
        self.kind=QComboBox(); self.kind.addItems(['航点','普通线条','航路','扇区','圆形','文字']); form.addWidget(self.kind)
        self.kind.currentIndexChanged.connect(self.kind_changed)
        self.objname=QLineEdit(); self.objname.setPlaceholderText('名称 / 文字内容'); form.addWidget(self.objname)
        form.addWidget(QLabel('每行：纬度,经度；可选 | 文字标注'))
        self.vertices=QPlainTextEdit(); self.vertices.setPlaceholderText('31.25,121.5\nN313000 E1220000'); form.addWidget(self.vertices)
        self.vertices.textChanged.connect(self.update_preview)
        self.radius=QDoubleSpinBox(); self.radius.setRange(.01,1000); self.radius.setValue(40); self.radius.setSuffix(' NM'); form.addWidget(self.radius); self.radius.valueChanged.connect(self.update_preview)
        self.width=QDoubleSpinBox(); self.width.setRange(.05,10); self.width.setValue(.6); self.width.setSuffix(' mm'); form.addWidget(self.width)
        self.dash=QCheckBox('虚线'); form.addWidget(self.dash)
        self.symbol=QComboBox(); [self.symbol.addItem(n,k) for k,n in [('triangle','空心三角（普通）'),('circle','圆形'),('square','方形'),('diamond','菱形'),('cross','十字')]]; form.addWidget(self.symbol); self.waypoint_style_button=QPushButton('选择航点样式（图形）'); self.waypoint_style_button.clicked.connect(self.waypoint_styles); form.addWidget(self.waypoint_style_button)
        self.font=default_font(12)
        self.stroke_alpha=QSpinBox(); self.stroke_alpha.setRange(0,100); self.stroke_alpha.setValue(100); self.stroke_alpha.setSuffix('%')
        self.fill_alpha=QSpinBox(); self.fill_alpha.setRange(0,100); self.fill_alpha.setValue(20); self.fill_alpha.setSuffix('%')
        self.fill_on=QCheckBox('启用区域填充'); self.fill_on.setChecked(True)
        self.rotation=QDoubleSpinBox(); self.rotation.setRange(-180,180); self.rotation.setSuffix('°')
        for title,widget in [('边界 / 文字不透明度',self.stroke_alpha),('填充不透明度',self.fill_alpha),('文字旋转',self.rotation)]:form.addWidget(QLabel(title)); form.addWidget(widget)
        form.addWidget(self.fill_on)
        for label,fn in [('描边 / 文字颜色',lambda:self.pick_style('draw_color')),('填充颜色',lambda:self.pick_style('draw_fill')),('字体 / 字重',self.pick_font),('应用 / 创建',lambda:self.guarded(self.commit_draw)),('清空 / 新建',lambda:self.start_draw(self.draw_kind)),('陆地颜色',lambda:self.basecolor('land')),('水体颜色',lambda:self.basecolor('sea')),('陆地国境线颜色',lambda:self.basecolor('border')),('海岸线颜色',lambda:self.basecolor('coast_color')),('保存工程',self.save),('打开工程',self.load),('导出地图',self.export)]:
            b=QPushButton(label); b.clicked.connect(fn); form.addWidget(b)
        scroll=QScrollArea(); scroll.setWidgetResizable(True); scroll.setWidget(panel)
        dock=QDockWidget('绘图 / 属性',self); dock.setWidget(scroll); self.addDockWidget(RIGHT,dock); self.editor_dock=dock
        bar=self.addToolBar('快捷操作'); bar.addAction('选择对象',self.select_mode); bar.addAction('编辑选中',self.edit_selected); bar.addAction('保存',self.save); bar.addAction('导出',self.export)
        self.list.itemDoubleClicked.connect(lambda *_:self.edit_selected())
    def setup_studio(self):
        # Replace the prototype toolbars with a persistent studio workspace.
        for bar in self.findChildren(QToolBar):
            self.removeToolBar(bar); bar.hide()
        self.editor_dock.setWindowTitle('坐标与属性')
        self.addDockWidget(RIGHT,self.editor_dock)
        layers=next(d for d in self.findChildren(QDockWidget) if d.widget() is self.list)
        self.addDockWidget(RIGHT,layers)
        self.list.setParent(None); layers.setWidget(QWidget(layers)); layer_panel=layers.widget(); layer_layout=QVBoxLayout(layer_panel); layer_layout.setContentsMargins(3,3,3,3); layer_layout.addWidget(self.list); self.list.hide(); self.folder_tree=QTreeWidget(); self.folder_tree.setHeaderHidden(True); layer_layout.insertWidget(0,self.folder_tree); self.folder_tree.setSelectionMode(enum(QAbstractItemView,"SelectionMode","ExtendedSelection")); self.folder_tree.itemSelectionChanged.connect(self.tree_selection); self.folder_tree.itemChanged.connect(self.tree_visibility); self.folder_tree.setContextMenuPolicy(enum(Qt,"ContextMenuPolicy","CustomContextMenu")); self.folder_tree.customContextMenuRequested.connect(lambda p:self.layer_menu(self.list.mapFromGlobal(self.folder_tree.viewport().mapToGlobal(p)))); self.folder_tree.itemDoubleClicked.connect(lambda *_:self.edit_selected())
        layer_buttons=QHBoxLayout(); layer_layout.addLayout(layer_buttons)
        for title,fn in [('上移',lambda:self.move(-1)),('下移',lambda:self.move(1)),('删除',self.delete),('变换',self.transform_selected),('复制',self.duplicate_layers),('编组',self.group_selected),('精确移动',self.precise_move)]:
            b=QPushButton(title); b.clicked.connect(fn); layer_buttons.addWidget(b)
        self.chart_properties=QDockWidget("表格 / 数据标识属性",self); self.addDockWidget(RIGHT,self.chart_properties); self.chart_properties.hide()
        self.splitDockWidget(self.editor_dock,layers,enum(Qt,'Orientation','Vertical'))
        self.resizeDocks([self.editor_dock],[360],enum(Qt,'Orientation','Horizontal'))
        top=QToolBar('工程',self); top.setMovable(False); self.addToolBar(top)
        for title,fn in [('新建',self.new_project),('打开',self.load),('保存',self.save),('撤销',self.undo),('重做',self.redo),('地图范围',self.extent_dialog),('回到制图区域',self.zoom_region),('导出地图',self.export)]:top.addAction(title,fn)
        tools=QToolBar('绘图工具',self); tools.setMovable(False); self.addToolBar(enum(Qt,'ToolBarArea','LeftToolBarArea'),tools)
        for title,fn in [('选择 / 移动对象',self.select_mode),('航点',self.start_waypoint),('线条',lambda:self.start_draw('line')),('航路',lambda:self.start_draw('airway')),('扇区',lambda:self.start_draw('polygon')),('文字',lambda:self.start_draw('text'))]:tools.addAction(title,fn)
        tools.addAction("数据标识",lambda:self.chart_editor("chart_box")); tools.addAction("表格",lambda:self.chart_editor("chart_table"))
        tools.addAction('机场与跑道',self.airport_editor)
        tools.addAction('航路走廊',self.corridor_editor)
        # Keep the existing multiline parser as the canonical input, and synchronize a spreadsheet view.
        panel=self.vertices.parentWidget(); layout=panel.layout(); pos=layout.indexOf(self.vertices)
        self.table=QTableWidget(0,3); self.table.setHorizontalHeaderLabels(['纬度','经度','可选标注']); self.table.horizontalHeader().setStretchLastSection(True); self.table.setMinimumHeight(150)
        layout.insertWidget(pos,self.table); self.vertices.setMaximumHeight(85)
        buttons=QHBoxLayout()
        for title,fn in [('＋ 顶点',self.append_vertex),('－ 顶点',self.remove_vertex),('↑',lambda:self.shift_vertex(-1)),('↓',lambda:self.shift_vertex(1)),('批量粘贴',self.paste_vertices)]:
            b=QPushButton(title); b.clicked.connect(fn); buttons.addWidget(b)
        layout.insertLayout(pos+1,buttons)
        self.syncing=False; self.table.itemChanged.connect(self.table_to_text); self.vertices.textChanged.connect(self.text_to_table)
        self.history=[]; self.future=[]; self.restoring=False
        self.setStyleSheet('QToolBar { spacing: 5px; padding: 5px; } QToolButton { padding: 7px; } QDockWidget { font-weight: bold; } QPushButton { padding: 5px; }')
        self.select_mode()
        self.shortcuts=[]; self.install_shortcuts()
        for action in self.menuBar().actions():
            if action.text()=='编辑':pass
    def shortcut_specs(self):
        from qgis.PyQt.QtGui import QKeySequence
        native=lambda k: QKeySequence(enum(QKeySequence,'StandardKey',k)).toString()
        return [('duplicate','复制图层','Ctrl+J',self.duplicate_layers),('precise_move','精确移动','C',self.precise_move),('preferences','首选项','Ctrl+,',self.preferences),('transform','多对象变换','Ctrl+T',self.transform_selected),('symbols','其他符号','S',self.symbol_library),('select','选择 / 移动对象','V',self.select_mode),('vertex','路径拉伸','A',self.vertex_select),('pan','视角平移','H',self.pan_mode),('pen','钢笔','P',self.pen_start),('finish','结束绘制','Esc',self.finish_escape),('delete','删除对象','Delete',self.delete),('undo','撤销',native('Undo'),self.undo),('redo','重做',native('Redo'),self.redo),('save','保存',native('Save'),self.save),('export','导出','Ctrl+Shift+E',self.export)]
    def install_shortcuts(self):
        from qgis.PyQt.QtGui import QKeySequence
        try: from qgis.PyQt.QtGui import QShortcut
        except ImportError: from qgis.PyQt.QtWidgets import QShortcut
        for sc in self.shortcuts:sc.setEnabled(False); sc.deleteLater()
        self.shortcuts=[]; store=QSettings('SectorMapStudio','Shortcuts')
        for key,title,default,fn in self.shortcut_specs():
            seq=QKeySequence(str(store.value(key,default)))
            if seq.isEmpty():continue
            sc=QShortcut(seq,self); sc.setContext(enum(Qt,'ShortcutContext','WindowShortcut')); sc.activated.connect(lambda f=fn:self.safe_shortcut(f)); self.shortcuts.append(sc)
    def shortcut_settings(self):
        from qgis.PyQt.QtGui import QKeySequence
        dlg=QDialog(self); dlg.setWindowTitle('快捷键设置'); form=QFormLayout(dlg); store=QSettings('SectorMapStudio','Shortcuts'); rows=[]
        for key,title,default,fn in self.shortcut_specs():
            edit=QKeySequenceEdit(QKeySequence(str(store.value(key,default)))); form.addRow(title,edit); rows.append((key,default,edit))
        reset=QPushButton('恢复默认'); form.addRow(reset); reset.clicked.connect(lambda:[e.setKeySequence(QKeySequence(d)) for k,d,e in rows])
        buttons=QDialogButtonBox(enum(QDialogButtonBox,'StandardButton','Ok')|enum(QDialogButtonBox,'StandardButton','Cancel')); form.addRow(buttons); buttons.rejected.connect(dlg.reject)
        def save_keys():
            values=[e.keySequence().toString() for k,d,e in rows]; active=[v for v in values if v]
            if len(set(active))!=len(active):QMessageBox.warning(dlg,'快捷键','存在重复快捷键'); return
            for (k,d,e),v in zip(rows,values):store.setValue(k,v)
            self.install_shortcuts(); dlg.accept()
        buttons.accepted.connect(save_keys); (getattr(dlg,'exec',None) or dlg.exec_)()
    def safe_shortcut(self,fn):
        w=QApplication.focusWidget()
        if isinstance(w,(QLineEdit,QPlainTextEdit,QTextEdit,QAbstractSpinBox,QComboBox)):
            if fn==self.undo and hasattr(w,'undo'):w.undo()
            elif fn==self.redo and hasattr(w,'redo'):w.redo()
            return
        if fn==self.precise_move and self.mode=='chart_place':self.placement_coordinates(); return
        fn()
    def improve_workspace(self):
        from qgis.PyQt.QtCore import QEvent
        self.vertices.hide(); self.kind.hide()
        layout=self.vertices.parentWidget().layout()
        self.coord_hint=next(w for w in self.vertices.parentWidget().findChildren(QLabel) if w.text().startswith('每行'))
        self.coord_hint.setText('纬度 / 经度（支持航空坐标）')
        self.single=QWidget(); row=QFormLayout(self.single)
        self.lat=QLineEdit(); self.lon=QLineEdit(); self.note=QLineEdit()
        row.addRow('纬度',self.lat); row.addRow('经度',self.lon); row.addRow('独立标注',self.note)
        layout.insertWidget(layout.indexOf(self.table),self.single)
        for w in (self.lat,self.lon,self.note):w.editingFinished.connect(self.single_changed)
        self.vertices.textChanged.connect(self.sync_single)
        self.objname.editingFinished.connect(self.auto_point_edit)
        for w in (self.lat,self.lon,self.note):w.editingFinished.connect(self.auto_point_edit)
        self.action_buttons={w.text():w for w in self.vertices.parentWidget().findChildren(QPushButton)}
        self.labels={w.text():w for w in self.vertices.parentWidget().findChildren(QLabel)}
        self.apply_button=self.action_buttons['应用 / 创建']; layout.removeWidget(self.apply_button); layout.insertWidget(2,self.apply_button)
        self.apply_button.setText('应用输入坐标')
        self.batch_button=QPushButton('批量坐标输入…'); self.batch_button.clicked.connect(self.paste_vertices); layout.insertWidget(3,self.batch_button)
        for key in ('陆地颜色','水体颜色','边界颜色','陆地国境线颜色','海岸线颜色','保存工程','打开工程','导出地图','清空 / 新建'):
            button=self.action_buttons.get(key)
            if button is not None:button.hide()
        self.list.setContextMenuPolicy(enum(Qt,'ContextMenuPolicy','CustomContextMenu')); self.list.customContextMenuRequested.connect(self.layer_menu)
        self.list.itemClicked.connect(lambda *_:self.layer_selected(self.list.currentRow()))
        self.canvas.setFocusPolicy(enum(Qt,'FocusPolicy','StrongFocus'))
        self.canvas.viewport().installEventFilter(self); self.canvas.installEventFilter(self)
        self.navigation=Navigation(self.canvas,self.pan)
        self.navigation.owner=self
        self.menuBar().addMenu("首选项").addAction("设置…",self.preferences)
        self.configure_fields('point')
        self.install_v6(); self.install_geo(); self.install_map_catalog(); self.editor_dock.hide(); self.object_menu=self.menuBar().addMenu("对象"); self.object_menu.addAction("精确坐标输入…",self.coordinate_entry); self.object_menu.addAction("批量尺寸校准…",self.calibrate_sizes)
    def coordinate_entry(self):
        choices=["航点","线条","航路","扇区","圆形","文字"]
        name,ok=QInputDialog.getItem(self,"精确坐标输入","对象类型",choices,0,False)
        if ok:self.start_draw(["point","line","airway","polygon","circle","text"][choices.index(name)]); self.objname.setFocus()
    def install_map_catalog(self):
        menu=self.menuBar().addMenu('地图')
        menu.addAction('导入地图数据包',self.load_map_catalog)
        self.province_action=menu.addAction('显示省级行政边界'); self.province_action.setCheckable(True); self.province_action.setChecked(self.show_province); self.province_action.toggled.connect(self.set_province_visible)
        menu.addAction('地图数据说明',lambda:QMessageBox.information(self,'地图数据','当前内置全球底图仅供概览，不是中国审图合规底图。地图数据需使用获授权的地理数据。'))
    def load_map_catalog(self):
        path,_=QFileDialog.getOpenFileName(self,'选择地图包清单','','JSON (*.json)')
        if not path:return
        def run():
            root=Path(path).parent; manifest=json.loads(Path(path).read_text(encoding='utf8')); loaded=[]
            for entry in manifest['layers']:
                d=dict(entry); d['path']=str(root/d['path']); loaded.append((d,self.geo_layer(d)))
            self.geo=loaded; self.geo_relist(); self.refresh()
        self.guarded(run)
    def install_geo(self):
        menu=self.menuBar().addMenu('地理数据')
        menu.addAction('添加河流 / 湖泊 / 行政边界',lambda:self.geo_import(False))
        menu.addAction('添加 DEM / 地形影像',lambda:self.geo_import(True))
        menu.addAction('管理地理图层',self.geo_manager)
        menu.addAction('生成地形晕渲',lambda:self.geo_process('hillshade'))
        menu.addAction('生成等高线',lambda:self.geo_process('contour'))
        dock=QDockWidget('地理底图',self); self.geo_list=QListWidget(); dock.setWidget(self.geo_list); self.addDockWidget(RIGHT,dock)
        self.geo_list.itemChanged.connect(self.geo_visibility); self.geo_list.itemDoubleClicked.connect(lambda *_:self.geo_manager())
    def geo_layer(self,d):
        l=QgsRasterLayer(d['path'],d['name']) if d['raster'] else QgsVectorLayer(d['path'],d['name'],'ogr')
        if not l.isValid():raise ValueError('无法读取地理数据：'+d['path'])
        if not l.crs().isValid():raise ValueError('数据缺少有效坐标参考系')
        if not d['raster']:
            if d.get('filter') and not l.setSubsetString(d['filter']):raise ValueError('筛选表达式无效')
            c=d.get('color','#78a9c2'); w=str(d.get('width',.25)); typ=l.geometryType()
            sym=QgsFillSymbol.createSimple({'color':c,'outline_color':c,'outline_width':w}) if typ==POLYGON else QgsLineSymbol.createSimple({'line_color':c,'line_width':w}) if typ==enum(Qgis,'GeometryType','Line') else QgsMarkerSymbol.createSimple({'color':c,'size':'2'})
            l.renderer().setSymbol(sym)
        if d['raster']:l.renderer().setOpacity(d.get('opacity',.35))
        else:l.setOpacity(d.get('opacity',1))
        return l
    def geo_add(self,d):
        l=self.geo_layer(d); self.geo.append((d,l)); self.geo_relist(); self.refresh()
    def geo_relist(self):
        self.geo_list.blockSignals(True); self.geo_list.clear()
        for idx in (0,5,1,2,3,4):
            n=['陆地国境线','海岸线','省界','陆地','水体','领海国境线'][idx]; v=self.base_visible[idx]
            item=QListWidgetItem(n); item.setFlags(item.flags()|CHECKABLE); item.setCheckState(CHECKED if v else UNCHECKED); self.geo_list.addItem(item)
        for d,l in self.geo:
            item=QListWidgetItem(d['name']); item.setData(enum(Qt,'ItemDataRole','UserRole'),d['id']); item.setFlags(item.flags()|CHECKABLE); item.setCheckState(CHECKED if d.get('visible',True) else UNCHECKED); self.geo_list.addItem(item)
        self.geo_list.blockSignals(False)
    def geo_visibility(self,*args):
        self.base_visible=[self.geo_list.item(i).checkState()==CHECKED for i in (0,2,3,4,5,1)]; self.show_province=self.base_visible[2]; self.province_action.blockSignals(True); self.province_action.setChecked(self.show_province); self.province_action.blockSignals(False)
        for i,(d,l) in enumerate(self.geo):d['visible']=self.geo_list.item(i+6).checkState()==CHECKED
        self.canvas.setCanvasColor(QColor(self.sea if self.base_visible[4] else '#ffffff'))
        self.refresh()
    def geo_import(self,raster):
        p,_=QFileDialog.getOpenFileName(self,'选择已授权地理数据','','Raster (*.tif *.tiff *.vrt *.img)' if raster else 'Vector (*.gpkg *.shp *.geojson)')
        if not p:return
        name,ok=QInputDialog.getText(self,'地理图层','名称',text=Path(p).stem)
        if not ok:return
        self.guarded(lambda:self.geo_add(dict(path=p,name=name,raster=raster,visible=True,opacity=.35 if raster else 1,color='#78a9c2')))
    def geo_manager(self):
        i=self.geo_list.currentRow()
        if i<0:return
        if i<6:
            self.basecolor(['border','mark_color','coast_color','border','land','sea'][i]); return
        i-=6
        d,l=self.geo[i]; d=dict(d)
        choices=['透明度','颜色与线宽','属性筛选（按名称等）','上移','下移','移除','数据来源 / 授权备注']
        action,ok=QInputDialog.getItem(self,'地理图层',d['name'],choices,0,False)
        if not ok:return
        if action=='移除':self.geo.pop(i)
        elif action in ('上移','下移'):
            j=i+(-1 if action=='上移' else 1)
            if 0<=j<len(self.geo):self.geo[i],self.geo[j]=self.geo[j],self.geo[i]
        else:
            if action=='透明度':
                v,ok=QInputDialog.getInt(self,'透明度','不透明度 %',round(d.get('opacity',1)*100),0,100)
                if ok:d['opacity']=v/100
            elif action=='颜色与线宽' and not d['raster']:
                d['color']=self.color(d.get('color','#78a9c2')); v,ok=QInputDialog.getDouble(self,'线宽','mm',d.get('width',.25),.01,10,2)
                if ok:d['width']=v
            elif action=='属性筛选（按名称等）' and not d['raster']:
                fields=', '.join(f.name() for f in l.fields()); v,ok=QInputDialog.getText(self,'数据筛选','字段：'+fields+'\n例如 name = \'长江\'（留空显示全部）',text=d.get('filter',''))
                if ok:d['filter']=v
            elif action=='数据来源 / 授权备注':
                v,ok=QInputDialog.getMultiLineText(self,'来源','记录来源、版本、授权及审图信息',d.get('source',''))
                if ok:d['source']=v
            try:self.geo[i]=(d,self.geo_layer(d))
            except Exception as e:QMessageBox.warning(self,'地理图层',str(e)); return
        self.geo_relist(); self.geo_list.setCurrentRow(min(i,len(self.geo)-1)+5); self.refresh()
    def geo_process(self,kind):
        i=self.geo_list.currentRow()
        if i<0 or not self.geo[i][0]['raster']:QMessageBox.warning(self,'地形','请先选择 DEM 高程栅格'); return
        d,l=self.geo[i]; p,_=QFileDialog.getSaveFileName(self,'保存地形结果','','GeoTIFF (*.tif)' if kind=='hillshade' else 'GeoPackage (*.gpkg)')
        if not p:return
        ext='.tif' if kind=='hillshade' else '.gpkg'; p=p if p.lower().endswith(ext) else p+ext
        def run():
            import processing
            params={'INPUT':l,'BAND':1,'OUTPUT':p}
            if kind=='hillshade':params.update(AZIMUTH=315,ALTITUDE=45,Z_FACTOR=1,SCALE=111120 if l.crs().isGeographic() else 1)
            else:
                v,ok=QInputDialog.getDouble(self,'等高线','等高距（DEM 高程单位）',200,1,10000,1)
                if not ok:return
                params.update(INTERVAL=v,FIELD_NAME='ELEV')
            processing.run('gdal:'+kind,params); self.geo_add(dict(path=p,name=Path(p).stem,raster=kind=='hillshade',visible=True,opacity=.35 if kind=='hillshade' else 1,color='#93866e',source=d.get('source','')))
        self.guarded(run)
    def configure_fields(self,k):
        if not hasattr(self,'single'):return
        if hasattr(self,'marker_size'):self.marker_size.setVisible(k=='point'); self.show_label.setVisible(k in ('point','airway')); self.text_size.setVisible(k=='text')
        multi=k in ('line','airway','polygon'); area=k in ('polygon','circle')
        self.single.setVisible(not multi); self.table.setVisible(multi)
        self.batch_button.setVisible(multi or k=='point')
        for key in ('＋ 顶点','－ 顶点','↑','↓','批量粘贴'):self.action_buttons[key].setVisible(multi and key!='批量粘贴')
        if hasattr(self,'minor_radius'):self.minor_radius.setVisible(k=='circle'); self.ellipse_angle.setVisible(k=='circle')
        self.radius.setVisible(k=='circle'); self.width.setVisible(k!='text'); self.dash.hide(); self.symbol.setVisible(k=='point'); self.waypoint_style_button.setVisible(k=='point')
        self.fill_alpha.setVisible(area or k=='point'); self.fill_on.setVisible(area); self.rotation.setVisible(k=='text')
        self.labels['填充不透明度'].setVisible(area or k=='point'); self.labels['文字旋转'].setVisible(k=='text')
        self.action_buttons['填充颜色'].setVisible(area or k=='point'); self.action_buttons['字体 / 字重'].setVisible(k in ('point','text','airway'))
        self.objname.setPlaceholderText('文字内容' if k=='text' else '航点名称' if k=='point' else '航路编号' if k=='airway' else '对象名称（可选）')
    def auto_point_edit(self):
        if getattr(self,'loading_props',False) or self.draw_kind!='point' or self.edit_index is None:return
        i=self.edit_index; mode=self.mode
        try:
            self.commit_draw(); self.edit_index=i; self.mode=mode
            self.tool_label.setText('航点属性 · 已更新')
        except Exception as e:self.statusBar().showMessage(str(e))
    def sync_single(self):
        if not hasattr(self,'single') or self.draw_kind in ('line','airway','polygon'):return
        row=self.vertices.toPlainText().splitlines(); a,_,note=(row[0] if row else '').partition('|')
        try:q=parse_pair(a); self.lat.setText(format(q[1],'.15g')); self.lon.setText(format(q[0],'.15g'))
        except Exception:self.lat.clear(); self.lon.clear()
        self.note.setText(note.strip())
    def single_changed(self):
        if self.draw_kind in ('line','airway','polygon'):return
        a,b,n=self.lat.text(),self.lon.text(),self.note.text()
        if a and b:self.vertices.setPlainText(a+','+b+(' | '+n if n else ''))
    def layer_selected(self,i):
        if self.mode=='select' and 0<=i<len(self.items):self.edit_selected(); self.mode='select'
    def layer_menu(self,pos):
        i=self.list.currentRow()
        if not 0<=i<len(self.items):return
        menu=QMenu(self); d=self.items[i][0]
        def lock():
            self.checkpoint(); d['locked']=not d.get('locked',False); self.list.item(i).setToolTip('已锁定' if d['locked'] else '')
        menu.addAction('解锁' if d.get('locked') else '锁定',lock)
        menu.addAction('上移',lambda:self.move(-1)); menu.addAction('下移',lambda:self.move(1))
        if d['kind'] in ('airway','line') and not d.get('locked'): 
            menu.addAction('从末端继续绘制',lambda:self.resume_path(i,False)); menu.addAction('从起点继续绘制',lambda:self.resume_path(i,True))
        if d.get('arc_params') and d.get('arc_geometry_key')==arc_geometry_key(d['coords']) and not d.get('locked'):menu.addAction('圆弧参数与采样…',lambda:self.arc_dialog(i))
        if d['kind']=='airway':menu.addAction('航路走廊设置…',lambda:self.corridor_editor(i))
        if d.get('airport'):menu.addAction('机场跑道布局…',lambda:self.airport_editor(i))
        if d.get('bound_id'):menu.addAction('标注与引出线样式…',lambda:self.leader_style(i)); menu.addAction('解除绑定',lambda:self.unbind_label(i))
        menu.addAction('编组所选图层…',self.group_selected); menu.addAction('移出文件夹',self.ungroup_selected)
        menu.addAction('复制图层',self.duplicate_layers); menu.addAction('精确移动…',self.precise_move); menu.addAction('删除',self.delete)
        menu.addAction('批量尺寸校准…',lambda:self.calibrate_sizes(True)); menu.addAction('定位',lambda:(self.canvas.setCenter(self.items[i][1].extent().center()),self.canvas.refresh()))
        (getattr(menu,'exec',None) or menu.exec_)(self.list.mapToGlobal(pos))
    def folder_clicked(self,item,column):
        role=enum(Qt,'ItemDataRole','UserRole'); ids=item.data(0,role) or []
        self.list.clearSelection()
        for i,(d,l) in enumerate(self.items):
            if d.get('id') in ids:self.list.item(i).setSelected(True)
        if len(ids)==1:
            for i,(d,l) in enumerate(self.items):
                if d.get('id')==ids[0]:self.list.setCurrentRow(i); break
    @diag.traced
    def sync_folder_tree(self):
        if not hasattr(self,'folder_tree'):return
        tree=self.folder_tree; role=enum(Qt,'ItemDataRole','UserRole'); selected={self.items[i][0]['id'] for i in self.selected_rows()}
        lookup={d.get('id'):d for d,l in self.items}; parents={d.get('bound_id') or d.get('parent_id') for d,l in self.items}; specs=[]
        for d,l in self.items:
            parent=lookup.get(d.get('bound_id') or d.get('parent_id')); root=parent or d
            gid=d.get('folder_id') or root.get('folder_id') or (root.get('id') if parent or d.get('id') in parents else None)
            specs.append((d,gid,d.get('folder_name') or root.get('folder_name') or root['name']))
        signature=tuple((d['id'],gid,name,d['name'],d['kind']) for d,gid,name in specs)
        previous=tree.blockSignals(True)
        try:
            if signature!=self._tree_signature:
                expanded={tree.topLevelItem(i).data(0,role+1):tree.topLevelItem(i).isExpanded() for i in range(tree.topLevelItemCount())}
                scroll=tree.verticalScrollBar().value(); tree.clear(); groups={}; nodes={}
                for d,gid,name in specs:
                    if gid:
                        if gid not in groups:
                            g=QTreeWidgetItem(tree,[name]); g.setData(0,role,[]); g.setData(0,role+1,gid); g.setFlags(g.flags()|CHECKABLE); groups[gid]=g
                        g=groups[gid]; g.setData(0,role,g.data(0,role)+[d['id']]); node=QTreeWidgetItem(g,[('文字 · ' if d['kind']=='text' else '')+d['name']])
                    else:node=QTreeWidgetItem(tree,[d['name']])
                    node.setData(0,role,[d['id']]); node.setFlags(node.flags()|CHECKABLE); nodes[d['id']]=node
                self._tree_nodes=nodes; self._tree_groups=groups; self._tree_signature=signature
                for gid,g in groups.items():g.setExpanded(expanded.get(gid,True))
                tree.verticalScrollBar().setValue(scroll)
            for d,gid,name in specs:
                node=self._tree_nodes[d['id']]; node.setCheckState(0,CHECKED if d.get('visible',True) else UNCHECKED)
                node.setSelected(d['id'] in selected)
            for gid,g in self._tree_groups.items():
                ids=g.data(0,role); g.setCheckState(0,UNCHECKED if all(lookup[i].get('folder_hidden') for i in ids) else CHECKED)
        finally:tree.blockSignals(previous)
    @diag.traced
    def tree_selection(self):
        role=enum(Qt,'ItemDataRole','UserRole'); ids={v for n in self.folder_tree.selectedItems() for v in (n.data(0,role) or [])}
        self.list.clearSelection()
        rows=[i for i,(d,l) in enumerate(self.items) if d['id'] in ids]
        if rows:self.list.setCurrentRow(rows[0])
        for i in rows:self.list.item(i).setSelected(True)
        if len(rows)==1:self.show_chart_properties(rows[0])
        else:self.chart_properties.hide()
    @diag.traced
    def show_chart_properties(self,i):
        d=self.items[i][0]
        if d['kind'] not in ('chart_table','chart_box') or d.get('locked'):
            self.chart_properties.hide(); return
        uid=d['id']; panel=QWidget(); form=QFormLayout(panel)
        def change(fn):
            j=next((j for j,(o,l) in enumerate(self.items) if o['id']==uid),None)
            if j is None or self.items[j][0].get('locked'):return
            o=copy.deepcopy(self.items[j][0]); fn(o); self.checkpoint(); self.items[j]=(o,self.build(o)); self.queue_refresh()
        def color(key):
            c=self.choose_color(d.get(key,'#ffffff'))
            if c.isValid():change(lambda o:o.update({key:c.name()}))
        for title,key in [('边框颜色','color'),('背景颜色','fill')]:
            b=QPushButton(title); b.clicked.connect(lambda checked=False,k=key:color(k)); form.addRow(b)
        fill=QCheckBox('显示背景'); fill.setChecked(d.get('fill_on',False)); fill.toggled.connect(lambda v:change(lambda o:o.update(fill_on=v))); form.addRow(fill)
        width=QDoubleSpinBox(); width.setRange(0,20); width.setValue(d.get('width',.6)); width.valueChanged.connect(lambda v:change(lambda o:o.update(width=v))); form.addRow('边框粗细',width)
        def font():
            f,ok=QFontDialog.getFont(default_font(12),self)
            if ok:change(lambda o:[o.setdefault('cell_styles',{}).setdefault(f'{r},{c}',{}).update(family=f.family(),size=f.pointSizeF(),bold=f.bold()) for r,row in enumerate(o['cells']) for c in range(len(row))])
        b=QPushButton('全部单元格字体'); b.clicked.connect(font); form.addRow(b)
        def text_color():
            c=self.choose_color(d.get('color','#202020'))
            if c.isValid():change(lambda o:[o.setdefault('cell_styles',{}).setdefault(f'{r},{j}',{}).update(color=c.name()) for r,row in enumerate(o['cells']) for j in range(len(row))])
        b=QPushButton('全部文字颜色'); b.clicked.connect(text_color); form.addRow(b)
        b=QPushButton('详细单元格设置'); b.clicked.connect(lambda:self.chart_editor(d['kind'],next(j for j,(o,l) in enumerate(self.items) if o['id']==uid))); form.addRow(b)
        self.chart_properties.setWidget(panel); self.chart_properties.show()
    @diag.traced
    def tree_visibility(self,node,column):
        if column!=0:return
        role=enum(Qt,'ItemDataRole','UserRole'); ids=set(node.data(0,role) or []); group=bool(node.data(0,role+1)); visible=node.checkState(0)==CHECKED
        changes=[(i,d) for i,(d,l) in enumerate(self.items) if d['id'] in ids and (not d.get('folder_hidden',False) if group else d.get('visible',True))!=visible]
        if not changes:return
        diag.note("visibility.change", "group", group, "visible", visible, "count", len(changes))
        self.checkpoint(); previous=self.list.blockSignals(True)
        try:
            for i,d in changes:
                if group:d['folder_hidden']=not visible
                else:
                    d['visible']=visible; self.list.item(i).setCheckState(CHECKED if visible else UNCHECKED)
        finally:self.list.blockSignals(previous)
        self.queue_refresh()
    def queue_refresh(self,*args):
        if not self._refresh_timer.isActive():self._refresh_timer.start(0)
    def flush_refresh(self):
        self.guarded(self.refresh)
    @diag.traced
    def group_selected(self):
        rows=[self.list.row(x) for x in self.list.selectedItems()]
        if not rows:return
        name,ok=QInputDialog.getText(self,'文件夹','文件夹名称')
        if not ok or not name.strip():return
        self.checkpoint(); gid=uuid.uuid4().hex
        for i in rows:self.items[i][0].update(folder_id=gid,folder_name=name.strip())
        self.refresh()
    def ungroup_selected(self):
        self.checkpoint()
        for x in self.list.selectedItems():
            d=self.items[self.list.row(x)][0]; d.pop('folder_id',None); d.pop('folder_name',None); d.pop('folder_hidden',None)
        self.refresh()
    def unbind_label(self,i):
        self.checkpoint(); d=self.items[i][0]; d.pop('bound_id',None); d.pop('bound_anchor',None); d.pop('leader_style',None); self.refresh()
    def leader_style(self,i):
        d=self.items[i][0]; choices=['普通标注','直线引出','折线引出','矩形标牌','圆角标牌','开放式标牌','多行数据标识','下划线标牌']; old=d.get('leader_style','普通标注')
        style,ok=QInputDialog.getItem(self,'标注风格','风格',choices,choices.index(old) if old in choices else 0,False)
        if not ok:return
        self.checkpoint(); d['leader_style']=style; d['boxed']=style in ('矩形标牌','圆角标牌','开放式标牌','多行数据标识'); self.items[i]=(d,self.build(d)); self.refresh()
    def leader_layer(self,d,lookup):
        target=lookup.get(d.get('bound_id')); style=d.get('leader_style','普通标注')
        if not target or style=='普通标注':return None
        a=target['coords'][0]; b=d['coords'][0]; pts=[a,b]
        if style=='折线引出':pts=[a,[(a[0]+b[0])/2,b[1]],b]
        return self.build(dict(kind='line',name='引出线',coords=pts,color=d.get('color','#315c91'),width=.22,stroke_alpha=d.get('stroke_alpha',100)))
    def install_v6(self):
        self.pending_refs={}; self.vertex_mode=False; self.drag_object=None
        self.ellipse_press=None
        layout=self.vertices.parentWidget().layout()
        self.minor_radius=QDoubleSpinBox(); self.minor_radius.setRange(.01,1000); self.minor_radius.setValue(40); self.minor_radius.setSuffix(' NM 短轴半径'); layout.insertWidget(layout.indexOf(self.radius)+1,self.minor_radius); self.minor_radius.valueChanged.connect(self.update_preview)
        self.ellipse_angle=QDoubleSpinBox(); self.ellipse_angle.setRange(-180,180); self.ellipse_angle.setSuffix('° 长轴方位'); layout.insertWidget(layout.indexOf(self.radius)+2,self.ellipse_angle); self.ellipse_angle.valueChanged.connect(self.update_preview)
        self.text_size=QDoubleSpinBox(); self.text_size.setRange(1,150); self.text_size.setSuffix(' pt 文字'); self.text_size.setValue(10); layout.insertWidget(layout.indexOf(self.symbol)+1,self.text_size); self.text_size.valueChanged.connect(self.change_text_size)
        self.marker_size=QDoubleSpinBox(); self.marker_size.setRange(.5,30); self.marker_size.setValue(3); self.marker_size.setSuffix(' mm 符号')
        self.show_label=QCheckBox('显示航点名称'); self.show_label.setChecked(True)
        layout.insertWidget(layout.indexOf(self.symbol)+1,self.marker_size); layout.insertWidget(layout.indexOf(self.symbol)+2,self.show_label)
        top=next(b for b in self.findChildren(QToolBar) if b.windowTitle()=='工程')
        snap=QToolButton(top); snap.setText('自动吸附'); snap.setCheckable(True); snap.setChecked(True); self.snap_enabled=snap
        menu=QMenu(snap); self.snap_points=menu.addAction('航点'); self.snap_vertices=menu.addAction('顶点'); self.snap_edges=menu.addAction('线段任意位置')
        for action in (self.snap_points,self.snap_vertices,self.snap_edges):action.setCheckable(True); action.setChecked(True)
        self.snap_distance=QSpinBox(); self.snap_distance.setRange(3,30); self.snap_distance.setValue(10); self.snap_distance.setSuffix(' px'); wa=QWidgetAction(menu); wa.setDefaultWidget(self.snap_distance); menu.addAction(wa)
        snap.setMenu(menu); snap.setPopupMode(enum(QToolButton,'ToolButtonPopupMode','MenuButtonPopup')); top.addWidget(snap)
        tools=next(b for b in self.findChildren(QToolBar) if b.windowTitle()=='绘图工具')
        group=QToolButton(tools); group.setText('曲线 / 形状'); menu=QMenu(group)
        for name,fn in [('钢笔',self.pen_start),('路径拉伸',self.vertex_select),('添加锚点',lambda:self.anchor_operation('add')),('删除锚点',lambda:self.anchor_operation('delete')),('转换锚点',self.convert_anchor_mode),('圆形 / 椭圆',lambda:self.start_draw('circle')),('圆弧',self.arc_dialog)]:menu.addAction(name,fn)
        group.setMenu(menu); group.setPopupMode(enum(QToolButton,'ToolButtonPopupMode','InstantPopup')); tools.addWidget(group)
        tools.addAction('其他符号',self.symbol_library); [self.symbol.addItem({'FIX':'空心三角','COMP-FIX':'实心三角','RNAV':'RNAV 航点','FLYOVER':'飞越航点'}.get(a,a),a) for a,b,c in SYMBOLS]; tools.addSeparator(); tools.addAction('视角平移',self.pan_mode); tools.addAction('视角框选缩放',self.view_zoom)
        self.list.setDragDropMode(enum(QAbstractItemView,'DragDropMode','InternalMove')); self.list.setDefaultDropAction(enum(Qt,'DropAction','MoveAction'))
        self.list.model().rowsMoved.connect(self.reorder_layers)
        for w in self.findChildren(QAbstractSpinBox)+self.findChildren(QComboBox)+self.findChildren(QSlider):w.installEventFilter(self)

        self.hover=QgsRubberBand(self.canvas,enum(Qgis,'GeometryType','Line') if hasattr(Qgis,'GeometryType') else QgsWkbTypes.LineGeometry); self.hover.setColor(QColor('#1689db')); self.hover.setWidth(2)
        self.list.setAlternatingRowColors(True); self.list.setSelectionMode(enum(QAbstractItemView,'SelectionMode','ExtendedSelection'))
        self.resume_index=None
        self.line_style=QComboBox(); self.line_style.addItems(['solid','dash','dot','dash dot','dash dot dot']); layout.insertWidget(layout.indexOf(self.dash)+1,self.line_style); self.line_style.currentTextChanged.connect(self.live_style)
        self.dash.hide()
        for w in (self.marker_size,self.show_label,self.width,self.stroke_alpha,self.fill_alpha,self.rotation,self.radius,self.symbol,self.dash,self.fill_on):
            sig=getattr(w,'valueChanged',None) or getattr(w,'toggled',None) or getattr(w,'currentIndexChanged',None)
            if sig:sig.connect(self.live_style)
        self.objname.editingFinished.connect(self.live_style)
        self.configure_fields(self.draw_kind); self.canvas.viewport().setMouseTracking(True); self.canvas.setFocus()
    def view_zoom(self):
        self.select_mode(); self.mode='view'; self.canvas.setMapTool(self.zoom)
    def reorder_layers(self,*args):
        lookup={d['id']:(d,l) for d,l in self.items}
        ids=[self.list.item(i).data(enum(Qt,'ItemDataRole','UserRole')) for i in range(self.list.count())]
        if len(ids)!=len(lookup) or set(ids)!=set(lookup):return
        self.checkpoint(); self.items=[lookup[i] for i in ids]; self.edit_index=None; self.resume_index=None; self.select_mode(); self.refresh()
    def import_coordinates(self):
        title,ok=QInputDialog.getItem(self,'批量导入','对象类型',['扇区','普通线条','航路'],0,False)
        if not ok:return
        self.start_draw({'扇区':'polygon','普通线条':'line','航路':'airway'}[title]); self.paste_vertices()
    def vertex_select(self):
        self.select_mode(); self.vertex_mode=True; self.anchor_convert=False; self.anchor_op=None
        i=self.list.currentRow()
        if 0<=i<len(self.items) and self.items[i][0].get("pen_nodes"):self.pen_preview(self.items[i][0]["pen_nodes"])
        self.canvas.setFocus()
    def change_text_size(self,value):
        if getattr(self,'loading_props',False):return
        self.font.setPointSizeF(value); self.live_style()
    def live_style(self,*args):
        if getattr(self,'loading_props',False) or self.edit_index is None or self.resume_index is not None:return
        i=self.edit_index
        if not 0<=i<len(self.items):return
        d=copy.deepcopy(self.items[i][0])
        if d.get('locked'):return
        d.update(name=self.objname.text().strip() or d['name'],size=self.marker_size.value(),show_label=self.show_label.isChecked(),width=self.width.value(),stroke_alpha=self.stroke_alpha.value(),fill_alpha=self.fill_alpha.value(),rotation=self.rotation.value(),symbol=self.symbol.currentData() or self.symbol.currentText(),dash=self.line_style.currentText()=='dash',line_style=self.line_style.currentText(),fill_on=self.fill_on.isChecked(),color=self.draw_color,fill=self.draw_fill,font=self.font.toString())
        if d==self.items[i][0]:return
        self.checkpoint(); self.items[i]=(d,self.build(d)); self.list.item(i).setText(d['name']); self.refresh()
    def pick_candidates(self,p,kind=None,locked=False):
        tol=self.canvas.mapUnitsPerPixel()*int(self.navigation.settings.value('pick_tolerance',8)); u=self.reference_unit(); g=QgsGeometry.fromPointXY(p); out=[]
        for i,(d,l) in enumerate(self.items):
            k=d['kind']
            if d.get('folder_hidden') or not d.get('visible',True) or (d.get('locked') and not locked) or (kind and k not in kind):continue
            if d.get('airport',{}).get('geo'):
                if any(f.geometry().distance(g)<=tol for f in l.getFeatures()):out.append(i)
                continue
            if k in ('point','text','chart_table','chart_box'):
                x=p.x()-d['coords'][0][0]; y=p.y()-d['coords'][0][1]; a=math.radians(d.get('rotation',0)); xx=x*math.cos(a)-y*math.sin(a); yy=x*math.sin(a)+y*math.cos(a)
                if k=='text':
                    font=default_font(10); font.fromString(d.get('font',font.toString())); size=max(1,font.pointSizeF()); fm=QFontMetricsF(font); ratio=size*u/max(1,fm.height()); w=fm.horizontalAdvance(d['name'])*ratio; h=size*u*1.5
                elif k.startswith('chart_'):w=d.get('box_w',240)*u*d.get('chart_scale',1); h=d.get('box_h',100)*u*d.get('chart_scale',1)
                else:w=h=d.get('size',3)*u*3
                if abs(xx)<=w/2+tol and abs(yy)<=h/2+tol:out.append(i)
            elif any(f.geometry().distance(g)<=tol+d.get('width',.5)*u*1.5 for f in l.getFeatures()):out.append(i)
        return out
    def choose_target(self, candidates, title='选择重叠对象'):
        # entries: (object index, return value, optional detail)
        if not candidates:return None
        if len(candidates)==1:return candidates[0][1]
        settings=self.navigation.settings
        force=bool(QApplication.keyboardModifiers() & enum(Qt,'KeyboardModifier','AltModifier'))
        if not settings.value('overlap_menu',True,type=bool) and not force:return candidates[0][1]
        menu=QMenu(self); menu.addSection(title+' · '+str(len(candidates)))
        band=QgsRubberBand(self.canvas,enum(Qgis,'GeometryType','Line') if hasattr(Qgis,'GeometryType') else QgsWkbTypes.LineGeometry); band.setColor(QColor('#2196f3')); band.setWidth(3)
        actions={}; names={'point':'符号','text':'文字','airway':'航路','line':'线条','polygon':'扇区','circle':'圆形','chart_table':'表格','chart_box':'数据标识'}
        def highlight(action):
            if action not in actions or not settings.value('pick_highlight',True,type=bool):band.hide(); return
            i,_=actions[action]; d,l=self.items[i]; f=next(l.getFeatures(),None)
            if f is not None:band.setToGeometry(f.geometry(),l); band.show()
        for i,value,detail in candidates:
            d=self.items[i][0]; action=menu.addAction(f"{names.get(d['kind'],d['kind'])} · {d['name']}  [{i+1}]"+(' · '+detail if detail else '')); actions[action]=(i,value)
        menu.hovered.connect(highlight)
        try:
            action=(getattr(menu,'exec',None) or menu.exec_)(QCursor.pos()); return actions[action][1] if action in actions else -1
        finally:
            band.hide(); self.canvas.scene().removeItem(band); menu.deleteLater()
    def hit(self,p):
        return self.choose_target([(i,i,'') for i in self.pick_candidates(p)])
    def update_links(self):
        lookup={d.get('id'):d['coords'][0] for d,l in self.items if d['kind']=='point'}
        for i,(d,l) in enumerate(self.items):
            if d['kind']=='text' and d.get('bound_id') in lookup:
                q=lookup[d['bound_id']]; old=d.get('bound_anchor',q)
                if list(q)!=list(old):
                    new=copy.deepcopy(d); new['coords']=[[d['coords'][0][0]+q[0]-old[0],d['coords'][0][1]+q[1]-old[1]]]; new['bound_anchor']=list(q); self.items[i]=(new,self.build(new))
                continue
            if d['kind']!='airway':continue
            new=copy.deepcopy(d)
            for j,ref in d.get('refs',{}).items():
                if ref in lookup and int(j)<len(new['coords']):new['coords'][int(j)]=list(lookup[ref])
            if new!=d:self.items[i]=(new,self.build(new))
    def pan_mode(self):
        self.select_mode(); self.mode='view'; self.canvas.setMapTool(self.pan); self.canvas.setFocus()
    def eventFilter(self,obj,event):
        from qgis.PyQt.QtCore import QEvent
        if event.type()==enum(QEvent,'Type','Wheel') and isinstance(obj,(QAbstractSpinBox,QComboBox,QSlider)):
            event.ignore(); return True
        if not hasattr(self,'canvas') or sip.isdeleted(self.canvas):return False
        if obj in (self.canvas,self.canvas.viewport()):
            t=event.type(); E=lambda n:enum(QEvent,'Type',n)
            if self.mode=='coordinate_pick' and t==E('KeyPress') and event.key()==enum(Qt,'Key','Key_Escape'):self.finish_escape(); return True
            if self.mode=='chart_place':
                if t==E('KeyPress') and event.key()==enum(Qt,'Key','Key_Escape'):self.select_mode(); return True
                if t==E('KeyPress') and event.key()==enum(Qt,'Key','Key_D'):
                    for key in ('size','chart_scale','font'):
                        if key in self.placement_default:self.chart_pending[key]=self.placement_default[key]
                    self.preview_table(); return True
                if t==E('KeyPress') and event.key()==enum(Qt,'Key','Key_C'):
                    self.placement_coordinates(); return True
                if t==E('KeyPress') and event.key() in (enum(Qt,'Key','Key_Return'),enum(Qt,'Key','Key_Enter')):
                    self.clicked(QgsPointXY(*self.chart_pending['coords'][0]),enum(Qt,'MouseButton','LeftButton')); return True
                if t==E('KeyPress') and event.key()==enum(Qt,'Key','Key_R'):self.rotation_dialog(); return True
                if obj is self.canvas.viewport():
                    if t==E('Wheel') and not event.modifiers() & enum(Qt,'KeyboardModifier','ControlModifier'):
                        d=self.chart_pending; key='chart_scale' if d['kind'] in ('chart_table','chart_box') else 'size'; d[key]=max(.05,min(500,d.get(key,1)*math.exp(event.angleDelta().y()/120*.12))); self.preview_table(); return True
                    if t==E('MouseMove') and not self.navigation.origin and not self.placement_fixed:
                        p=self.canvas.getCoordinateTransform().toMapCoordinates(event.pos().x(),event.pos().y()); self.chart_pending['coords']=[[p.x(),p.y()]]; self.preview_table()
            if self.mode=='select' and t==E('MouseButtonDblClick') and obj is self.canvas.viewport():
                p=self.canvas.getCoordinateTransform().toMapCoordinates(event.pos().x(),event.pos().y()); i=self.hit(p)
                if i is not None and i>=0 and self.items[i][0]['kind'] in ('chart_table','chart_box'):self.inline_chart(i); return True
            if self.mode=='pen' and self.pen_event(obj,event):return True
            if self.mode=='select' and self.path_edit_event(obj,event):return True
            if t==E('KeyPress') and self.mode=='editor' and self.draw_kind in ('line','airway','polygon') and (self.edit_index is None or self.resume_index is not None):
                key=event.key()
                if key in (enum(Qt,'Key','Key_Return'),enum(Qt,'Key','Key_Enter'),enum(Qt,'Key','Key_Escape')):
                    if key==enum(Qt,'Key','Key_Escape'):self.finish_escape()
                    else:self.finish_escape()
                    return True
                if key==enum(Qt,'Key','Key_Backspace'):
                    self.undo(); return True
            if t==E('KeyPress') and self.mode=='select' and event.key()==enum(Qt,'Key','Key_Backspace'):
                self.delete(); return True
            if hasattr(self,'hover') and obj is self.canvas.viewport() and self.canvas.mapTool()==self.click:
                if t in (E('MouseMove'),E('MouseButtonPress'),E('MouseButtonRelease')):
                    p=self.canvas.getCoordinateTransform().toMapCoordinates(event.pos().x(),event.pos().y())
                    if t==E('MouseButtonPress') and self.mode=='select' and event.button()==enum(Qt,'MouseButton','LeftButton'):
                        i=self.hit(p)
                        if i==-1:return True
                        if i is None:self.list.clearSelection(); self.edit_index=None; return True
                        vertex_mode=self.vertex_mode; self.list.setCurrentRow(i);
                        if self.items[i][0]["kind"] not in ("chart_table","chart_box") and not self.items[i][0].get("airport"):self.edit_selected()
                        self.mode='select'; self.vertex_mode=vertex_mode
                        d=self.items[i][0]; pts=d['coords']; j=min(range(len(pts)),key=lambda j:math.hypot(pts[j][0]-p.x(),pts[j][1]-p.y()))
                        self.drag_object=(i,copy.deepcopy(d),p,j if self.vertex_mode and d['kind'] in ('line','airway','polygon') else None) if QApplication.mouseButtons() & enum(Qt,'MouseButton','LeftButton') else None; return True
                    if t==E('MouseMove') and self.drag_object:
                        i,d,origin,j=self.drag_object; dx=p.x()-origin.x(); dy=p.y()-origin.y(); pts=copy.deepcopy(d['coords'])
                        for k,v in enumerate(pts):
                            if j is None or j==k:pts[k]=[v[0]+dx,v[1]+dy]
                        geom=QgsGeometry.fromPointXY(QgsPointXY(*pts[0])) if len(pts)==1 else QgsGeometry.fromPolylineXY([QgsPointXY(*v) for v in pts]); self.hover.setToGeometry(geom,None); return True
                    if t==E('MouseButtonRelease') and self.drag_object:
                        i,d,origin,j=self.drag_object; self.drag_object=None; self.hover.reset(enum(Qgis,'GeometryType','Line') if hasattr(Qgis,'GeometryType') else QgsWkbTypes.LineGeometry)
                        dx=p.x()-origin.x(); dy=p.y()-origin.y()
                        if math.hypot(dx,dy)<self.canvas.mapUnitsPerPixel()*2:return True
                        if d['kind']=='circle':d['center']=[d['center'][0]+dx,d['center'][1]+dy]
                        for k,v in enumerate(d['coords']):
                            if j is None or j==k:d['coords'][k]=[v[0]+dx,v[1]+dy]
                        if any(abs(v[0])>180 or abs(v[1])>90 for v in d['coords']):return True
                        if d['kind']=='polygon' and not QgsGeometry.fromPolygonXY([[QgsPointXY(*v) for v in d['coords']+[d['coords'][0]]]]).isGeosValid():return True
                        if d.get('pen_nodes') and j is None:d['pen_nodes']=[([a[0]+dx,a[1]+dy],h) for a,h in d['pen_nodes']]
                        if d['kind']=='airway':d['refs']={} if j is None else {k:v for k,v in d.get('refs',{}).items() if int(k)!=j}
                        self.checkpoint(); self.items[i]=(d,self.build(d)); self.update_links(); self.refresh();
                        if d["kind"] not in ("chart_table","chart_box") and not d.get("airport"):self.edit_selected()
                        self.mode='select'; return True
                    if t==E('MouseMove') and self.mode=='editor' and self.draw_kind in ('line','airway','polygon') and (self.edit_index is None or self.resume_index is not None):
                        try:
                            pts=self.editor_points(); q,ref=self.snap_at(p)
                            if pts:self.hover.setToGeometry(QgsGeometry.fromPolylineXY([QgsPointXY(*pts[-1]),QgsPointXY(*q)]),None)
                        except Exception:pass

        return super().eventFilter(obj,event)
    def rotation_dialog(self):
        d=self.chart_pending; old=d.get('rotation',0)
        dlg=QDialog(self); dlg.setWindowTitle('旋转角度'); lay=QFormLayout(dlg); field=QLineEdit(str(old)); lay.addRow('角度（顺时针为正）',field)
        buttons=QDialogButtonBox(enum(QDialogButtonBox,'StandardButton','Ok')|enum(QDialogButtonBox,'StandardButton','Cancel')); lay.addRow(buttons)
        def preview():
            try:
                a=float(field.text()); assert math.isfinite(a)
                d['rotation']=a%360; self.preview_table(); buttons.button(enum(QDialogButtonBox,'StandardButton','Ok')).setEnabled(True)
            except (ValueError,AssertionError):buttons.button(enum(QDialogButtonBox,'StandardButton','Ok')).setEnabled(False)
        field.textChanged.connect(preview); buttons.accepted.connect(dlg.accept); buttons.rejected.connect(dlg.reject); field.selectAll()
        if not (getattr(dlg,'exec',None) or dlg.exec_)():d['rotation']=old; self.preview_table()
        self.canvas.setFocus()
    def convert_anchor_mode(self):
        self.vertex_select(); self.anchor_convert=True
    def anchor_operation(self,op):
        self.vertex_select(); self.anchor_op=op; self.statusBar().showMessage('点击路径添加锚点' if op=='add' else '点击锚点删除')
    def modify_anchor(self,i,q,tol):
        d=copy.deepcopy(self.items[i][0]); nodes=d.get('pen_nodes'); closed=d.get('pen_closed',False); pts=[a for a,h in nodes] if nodes else d['coords']; op=self.anchor_op
        if d.get('locked') or d.get('folder_hidden') or d['kind'] not in ('line','airway','polygon'):return
        if op=='delete':
            n=len(pts)-int(bool(closed)); dist,j=min((math.hypot(a[0]-q[0],a[1]-q[1]),j) for j,a in enumerate(pts[:n]))
            if dist>tol or n<=(3 if closed or d['kind']=='polygon' else 2):return
            if nodes:
                nodes.pop(j)
                if closed:nodes[-1]=copy.deepcopy(nodes[0])
            else:pts.pop(j)
        else:
            if nodes:
                candidates=[(*pen_nearest(pen_controls(a,b),q),k) for k,(a,b) in enumerate(zip(nodes,nodes[1:]))]
                if not candidates:return
                dist,t,k=min(candidates)
                if dist>tol or not 1e-7<t<1-1e-7:return
                nodes=pen_insert(nodes,k,t,closed); d['pen_nodes']=nodes; j=k+1
            else:
                seq=pts+([pts[0]] if d['kind']=='polygon' else []); candidates=[]
                for j,(a,b) in enumerate(zip(seq,seq[1:])):
                    dx=b[0]-a[0]; dy=b[1]-a[1]; den=dx*dx+dy*dy
                    if den:
                        t=max(0,min(1,((q[0]-a[0])*dx+(q[1]-a[1])*dy)/den)); v=[a[0]+t*dx,a[1]+t*dy]; candidates.append((math.hypot(v[0]-q[0],v[1]-q[1]),j+1,t,v))
                if not candidates:return
                dist,j,t,v=min(candidates)
                if dist>tol or not 0<t<1:return
                pts.insert(j,v)
        if nodes:d['coords']=self.pen_samples(nodes)
        if d['kind']=='airway':d['refs']={str(int(k)+(1 if op=='add' else -1) if int(k)>=j+(op=='delete') else int(k)):v for k,v in d.get('refs',{}).items() if op!='delete' or int(k)!=j}
        if d['kind']=='polygon' and not QgsGeometry.fromPolygonXY([[QgsPointXY(*v) for v in pts+[pts[0]]]]).isGeosValid():return
        self.checkpoint(); self.items[i]=(d,self.build(d)); self.refresh()
        if nodes:self.pen_preview(nodes)
    def path_edit_event(self,obj,event):
        if not self.vertex_mode or obj is not self.canvas.viewport():return False
        E=lambda n:enum(QEvent,'Type',n); t=event.type()
        if t not in (E('MouseButtonPress'),E('MouseMove'),E('MouseButtonRelease')):return False
        p=self.canvas.getCoordinateTransform().toMapCoordinates(event.pos().x(),event.pos().y()); q=[p.x(),p.y()]; tol=self.canvas.mapUnitsPerPixel()*10
        i=self.list.currentRow(); drag=getattr(self,'path_drag',None)
        if t==E('MouseButtonPress') and event.button()==enum(Qt,'MouseButton','LeftButton'):
            if getattr(self,'anchor_op',None):
                if 0<=i<len(self.items):self.modify_anchor(i,q,tol)
                return True
            if 0<=i<len(self.items) and self.items[i][0].get('pen_nodes'):
                d=self.items[i][0]; nodes=d['pen_nodes']; candidates=[]
                if not d.get('locked'):
                    for j,(a,h) in enumerate(nodes):
                        for side,offset in [(0,[0,0])]+[(side,v) for side,v in zip((1,-1),pen_offsets(h)) if any(v)]:
                            dist=math.hypot(q[0]-a[0]-offset[0],q[1]-a[1]-offset[1]); candidates.append((dist,j,side))
                if candidates and min(candidates)[0]<=tol:
                    _,j,side=min(candidates); self.path_drag=(i,copy.deepcopy(d),j,side); return True
            i=self.hit(p)
            if i is not None and i>=0 and self.items[i][0].get('pen_nodes'):
                self.list.setCurrentRow(i); self.pen_preview(self.items[i][0]['pen_nodes']); return True
        if drag and t in (E('MouseMove'),E('MouseButtonRelease')):
            i,d,j,side=drag; nodes=copy.deepcopy(d['pen_nodes']); a,h=nodes[j]
            if side:
                out,inc=pen_offsets(h); v=[q[k]-a[k] for k in range(2)]; nodes[j]=(a,(v+inc) if side==1 else (out+v))
            elif getattr(self,'anchor_convert',False):nodes[j]=(a,[q[k]-a[k] for k in range(2)])
            else:nodes[j]=(q,h)
            if d.get('pen_closed') and j in (0,len(nodes)-1):nodes[-1 if j==0 else 0]=copy.deepcopy(nodes[j])
            self.pen_preview(nodes)
            if t==E('MouseButtonRelease'):
                self.path_drag=None; d['pen_nodes']=nodes; d['coords']=self.pen_samples(nodes); self.checkpoint(); self.items[i]=(d,self.build(d)); self.refresh(); self.pen_preview(nodes)
            return True
        return False
    def edit_pen_nodes(self):
        i=self.list.currentRow()
        if not 0<=i<len(self.items):return
        d=copy.deepcopy(self.items[i][0]); nodes=d.get('pen_nodes')
        if not nodes or d.get('locked'):return
        dlg=QDialog(self); dlg.setWindowTitle('钢笔节点与控制柄'); lay=QVBoxLayout(dlg); grid=QTableWidget(len(nodes),6); grid.setHorizontalHeaderLabels(['经度','纬度','出柄经度偏移','出柄纬度偏移','入柄经度偏移','入柄纬度偏移']); lay.addWidget(grid)
        for r,(a,h) in enumerate(nodes):
            for c,v in enumerate(list(a)+sum(pen_offsets(h),[])):grid.setItem(r,c,QTableWidgetItem(str(v)))
        b=QPushButton('地图拾取选中节点'); lay.addWidget(b)
        def pick():
            r=grid.currentRow()
            if r>=0:self.coordinate_picker(dlg,lambda p:(grid.setItem(r,0,QTableWidgetItem(str(p.x()))),grid.setItem(r,1,QTableWidgetItem(str(p.y())))))
        b.clicked.connect(pick); buttons=QDialogButtonBox(enum(QDialogButtonBox,'StandardButton','Ok')|enum(QDialogButtonBox,'StandardButton','Cancel')); lay.addWidget(buttons); buttons.accepted.connect(dlg.accept); buttons.rejected.connect(dlg.reject)
        if self.nonmodal_wait(dlg):
            try:
                vals=[[float(grid.item(r,c).text()) for c in range(6)] for r in range(grid.rowCount())]; d['pen_nodes']=[(v[:2],v[2:]) for v in vals]; d['coords']=self.pen_samples(d['pen_nodes']); self.checkpoint(); self.items[i]=(d,self.build(d)); self.refresh()
            except Exception as e:QMessageBox.warning(self,'节点',str(e))
    def pen_start(self):
        self.start_draw('line'); self.mode='pen'; self.pen_nodes=[]; self.pen_press=None
        self.objname.setText(self.next_name('pen')); self.tool_label.setText('单击直线 · 拖动曲线 · Enter / Esc 结束')
    def pen_samples(self,nodes):
        if not nodes:return []
        pts=[nodes[0][0]]
        for (a,h),(b,j) in zip(nodes,nodes[1:]):
            _,c,d,_=pen_controls((a,h),(b,j))
            steps=48 if c!=a or d!=b else 1
            for i in range(1,steps+1):
                t=i/steps; u=1-t
                pts.append([u**3*a[k]+3*u*u*t*c[k]+3*u*t*t*d[k]+t**3*b[k] for k in range(2)])
        return pts
    def pen_event(self,obj,event):
        E=lambda n:enum(QEvent,'Type',n); t=event.type()
        if t==E('KeyPress'):
            if event.key() in [enum(Qt,'Key',k) for k in ('Key_Return','Key_Enter','Key_Escape')]:self.pen_finish(); return True
            if event.key()==enum(Qt,'Key','Key_Backspace'):
                if self.pen_nodes:self.pen_nodes.pop()
                self.pen_preview(self.pen_nodes); return True
        if obj is not self.canvas.viewport():return False
        if t not in (E('MouseButtonPress'),E('MouseButtonRelease'),E('MouseMove')):return False
        p=self.canvas.getCoordinateTransform().toMapCoordinates(event.pos().x(),event.pos().y()); q=[p.x(),p.y()]
        if t==E('MouseButtonPress') and event.button()==enum(Qt,'MouseButton','LeftButton'):
            if len(self.pen_nodes)>=3 and math.hypot(q[0]-self.pen_nodes[0][0][0],q[1]-self.pen_nodes[0][0][1])<=self.canvas.mapUnitsPerPixel()*10:
                self.pen_nodes.append(copy.deepcopy(self.pen_nodes[0])); self.pen_finish(); return True
            self.pen_press=q; return True
        if t==E('MouseMove'):
            a=self.pen_press or q; h=[q[k]-a[k] for k in range(2)]; self.pen_preview(self.pen_nodes+[(a,h)]); return True
        if t==E('MouseButtonRelease') and self.pen_press is not None and event.button()==enum(Qt,'MouseButton','LeftButton'):
            a=self.pen_press; self.pen_press=None; h=[q[k]-a[k] for k in range(2)]
            if math.hypot(*h)<self.canvas.mapUnitsPerPixel()*3:h=[0,0]
            self.pen_nodes.append((a,h)); self.pen_preview(self.pen_nodes); return True
        return False
    def pen_preview(self,nodes):
        pts=self.pen_samples(nodes)
        line=enum(Qgis,'GeometryType','Line') if hasattr(Qgis,'GeometryType') else QgsWkbTypes.LineGeometry
        if not hasattr(self,'pen_handles'):
            self.pen_handles=QgsRubberBand(self.canvas,line); self.pen_handles.setColor(QColor('#4384cc')); self.pen_handles.setWidth(1)
            self.pen_anchors=QgsRubberBand(self.canvas,enum(Qgis,'GeometryType','Point') if hasattr(Qgis,'GeometryType') else QgsWkbTypes.PointGeometry); self.pen_anchors.setColor(QColor('#4384cc')); self.pen_anchors.setIconSize(7)
        lines=[]; marks=[]
        for a,h in nodes:
            marks.append(QgsPointXY(*a))
            if any(h):
                ends=[QgsPointXY(a[0]+v[0],a[1]+v[1]) for v in pen_offsets(h) if any(v)]; lines.extend([[QgsPointXY(*a),e] for e in ends]); marks.extend(ends)
        self.pen_handles.setToGeometry(QgsGeometry.fromMultiPolylineXY(lines),None); self.pen_anchors.setToGeometry(QgsGeometry.fromMultiPointXY(marks),None); self.pen_handles.show(); self.pen_anchors.show()
        if len(pts)>1:self.hover.setToGeometry(QgsGeometry.fromPolylineXY([QgsPointXY(*p) for p in pts]),None)
        else:self.hover.reset(enum(Qgis,'GeometryType','Line') if hasattr(Qgis,'GeometryType') else QgsWkbTypes.LineGeometry)
    def pen_finish(self):
        pts=self.pen_samples(self.pen_nodes)
        if len(pts)<2:self.select_mode(); return
        self.pending_pen_nodes=copy.deepcopy(self.pen_nodes); self.mode='editor'; self.vertices.setPlainText('\n'.join(f'{p[1]:.15g},{p[0]:.15g}' for p in pts)); self.guarded(self.commit_draw); self.pending_pen_nodes=None
    def nonmodal_wait(self,dlg):
        loop=QEventLoop(); dlg.setWindowModality(enum(Qt,'WindowModality','NonModal')); dlg.finished.connect(loop.quit); dlg.show(); (getattr(loop,'exec',None) or loop.exec_)(); return dlg.result()
    def coordinate_picker(self,dlg,callback):
        previous=self.mode; previous_tool=self.canvas.mapTool(); dlg.hide(); self.mode='coordinate_pick'; self.canvas.setMapTool(self.click); self.canvas.setFocus(); self.statusBar().showMessage('地图拾取坐标 · 左键确认 · Esc返回')
        def finish(p=None):
            self.coordinate_callback=None; self.mode=previous; self.canvas.setMapTool(previous_tool)
            if p is not None:callback(p)
            dlg.show(); dlg.raise_(); dlg.activateWindow()
        self.coordinate_callback=finish
    def coordinate_button(self,dlg,lat,lon):
        b=QPushButton('在地图上选择位置'); b.clicked.connect(lambda:self.coordinate_picker(dlg,lambda p:(lat.setText(f'{p.y():.12f}'),lon.setText(f'{p.x():.12f}')))); return b
    def arc_dialog(self, index=None):
        old=self.items[index][0] if index is not None else None
        if old and old.get('locked'):return
        params=old.get('arc_params',{}) if old else {}
        if old is None:self.start_draw('line')
        dlg=QDialog(self); dlg.setWindowTitle('精确圆弧'); form=QFormLayout(dlg)
        c=self.canvas.extent().center(); center=params.get('center',[c.x(),c.y()]); lat=QLineEdit(str(center[1])); lon=QLineEdit(str(center[0])); form.addRow('圆心纬度',lat); form.addRow('圆心经度',lon); form.addRow(self.coordinate_button(dlg,lat,lon))
        r=QDoubleSpinBox(); r.setDecimals(4); r.setRange(.01,5000); r.setValue(params.get('radius_nm',20)); r.setSuffix(' NM'); form.addRow('半径',r)
        a=QDoubleSpinBox(); b=QDoubleSpinBox()
        for w in (a,b):w.setRange(0,360); w.setDecimals(6)
        a.setValue(params.get('start',0)); b.setValue(params.get('end',90)); form.addRow('起始方位角（顺时针）',a); form.addRow('结束方位角',b)
        mode=QComboBox(); mode.addItems(['固定间隔','自动（近似弦高误差）']); mode.setCurrentIndex(int(params.get('auto',False))); form.addRow('采样方式',mode)
        step=QDoubleSpinBox(); step.setDecimals(4); step.setRange(.01,180); step.setValue(params.get('step',.25)); step.setSuffix('°'); form.addRow('采样间隔',step)
        error=QDoubleSpinBox(); error.setDecimals(2); error.setRange(.01,10000); error.setValue(params.get('error_m',1)); error.setSuffix(' m'); form.addRow('目标误差（近似）',error)
        info=QLabel(); info.setWordWrap(True); form.addRow(info)
        def effective():return arc_auto_step(r.value(),error.value()) if mode.currentIndex() else step.value()
        def update(*args):
            step.setEnabled(not mode.currentIndex()); error.setEnabled(bool(mode.currentIndex())); n=len(arc_bearings(a.value(),b.value(),effective()))-1; info.setText(f'实际间隔上限 {effective():.4f}° · {n} 条线段；保留精确终点。自动模式为平面弦高估算。')
        for w in (r,a,b,step,error):w.valueChanged.connect(update)
        mode.currentIndexChanged.connect(update); update()
        buttons=QDialogButtonBox(enum(QDialogButtonBox,'StandardButton','Ok')|enum(QDialogButtonBox,'StandardButton','Cancel')); buttons.accepted.connect(dlg.accept); buttons.rejected.connect(dlg.reject); form.addRow(buttons)
        if not self.nonmodal_wait(dlg):self.select_mode(); return
        def create():
            center=parse_pair(lat.text()+','+lon.text()); da=QgsDistanceArea(); da.setSourceCrs(QgsCoordinateReferenceSystem('EPSG:4326'),self.project.transformContext()); da.setEllipsoid('WGS84'); pts=[]
            for bearing in arc_bearings(a.value(),b.value(),effective()):
                q=da.computeSpheroidProject(QgsPointXY(*center),r.value()*1852,math.radians(bearing)); pts.append([q.x(),q.y()])
            if max(p[0] for p in pts)-min(p[0] for p in pts)>180:raise ValueError('暂不支持跨日期变更线圆弧')
            meta=dict(center=center,radius_nm=r.value(),start=a.value(),end=b.value(),step=step.value(),auto=bool(mode.currentIndex()),error_m=error.value(),effective_step=effective())
            if old is not None:
                d=copy.deepcopy(old); d['coords']=pts; d['arc_params']=meta; d['arc_geometry_key']=arc_geometry_key(pts); layer=self.build(d); self.checkpoint(); self.items[index]=(d,layer); self.refresh(); self.select_mode(); return
            self.objname.setText(self.next_name('arc')); self.vertices.setPlainText('\n'.join(f'{p[1]:.15g},{p[0]:.15g}' for p in pts)); self.pending_arc_params=meta
            try:self.commit_draw()
            finally:self.pending_arc_params=None
        self.guarded(create)
    def append_vertex(self):
        r=self.table.rowCount(); self.table.insertRow(r); self.table.setCurrentCell(r,0); self.table.editItem(self._cell(r,0))
    def _cell(self,r,c):
        item=self.table.item(r,c)
        if item is None: item=QTableWidgetItem(''); self.table.setItem(r,c,item)
        return item
    def remove_vertex(self):
        r=self.table.currentRow()
        if r>=0:self.table.removeRow(r); self.table_to_text()
    def shift_vertex(self,delta):
        r=self.table.currentRow(); j=r+delta
        if r<0 or not 0<=j<self.table.rowCount():return
        self.syncing=True
        for c in range(3):
            a=self._cell(r,c).text(); b=self._cell(j,c).text(); self._cell(r,c).setText(b); self._cell(j,c).setText(a)
        self.syncing=False; self.table.setCurrentCell(j,0); self.table_to_text()
    def paste_vertices(self):
        text,ok=QInputDialog.getMultiLineText(self,'批量坐标输入','每行一组坐标，可用 | 添加独立文字',QApplication.clipboard().text())
        if not ok:return
        rows=[r.strip() for r in text.splitlines() if r.strip()]
        if not rows:return
        for i,r in enumerate(rows):
            try:parse_pair(r.partition('|')[0])
            except ValueError as e:QMessageBox.warning(self,'坐标错误',f'第 {i+1} 行：{e}'); return
        k=self.draw_kind
        if k=='point':
            before=self.snapshot(); history=list(self.history); future=list(self.future)
            try:
                for r in rows:
                    self.edit_index=None; self.pending_refs={}; self.objname.setText(self.next_name('point')); self.vertices.setPlainText(r); self.commit_draw()
                self.history=history+[before]; self.future=[]
            except Exception as e:
                self.restore(before); self.history=history; self.future=future; QMessageBox.warning(self,'坐标错误',str(e)); return
            self.start_draw(k); return
        if k=='airway' and self.edit_index is None and not self.name_airway():return
        old=self.vertices.toPlainText(); refs=dict(self.pending_refs)
        self.pending_refs={}; self.vertices.setPlainText('\n'.join(rows))
        try:self.commit_draw()
        except Exception as e:
            self.pending_refs=refs; self.vertices.setPlainText(old); QMessageBox.warning(self,'坐标错误',str(e))
    def table_to_text(self,*args):
        if self.syncing:return
        self.syncing=True
        rows=[]
        for r in range(self.table.rowCount()):
            a=self.table.item(r,0); b=self.table.item(r,1); a=a.text().strip() if a else ''; b=b.text().strip() if b else ''
            label=self.table.item(r,2); label=label.text().strip() if label else ''
            if a or b:rows.append(a+(','+b if b else '')+(' | '+label if label else ''))
        self.vertices.setPlainText('\n'.join(rows)); self.syncing=False
    def text_to_table(self):
        if self.syncing:return
        self.syncing=True; rows=self.vertices.toPlainText().splitlines(); self.table.setRowCount(len(rows))
        for r,row in enumerate(rows):
            try:
                coord,_,label=row.partition('|'); p=parse_pair(coord); values=[format(p[1],'.15g'),format(p[0],'.15g')]
            except Exception:values=[row.partition('|')[0],'']
            values.append(row.partition('|')[2].strip())
            for c,v in enumerate(values):self.table.setItem(r,c,QTableWidgetItem(v))
        self.syncing=False
    def snapshot(self):
        return json.dumps(dict(objects=[d for d,l in self.items],default_scale=self.default_scale),ensure_ascii=False)
    def checkpoint(self):
        if hasattr(self,'history') and not self.restoring:self.history.append(self.snapshot()); self.future.clear()
    def restore(self,state):
        self.restoring=True
        try:
            self.edit_index=None; self.resume_index=None; self.pending_refs={}; self.vertices.clear(); self.preview.reset(POLYGON); self.items=[]; self.list.clear()
            data=json.loads(state)
            if isinstance(data,dict):self.default_scale=data.get('default_scale',1.0); data=data['objects']
            for d in data:self.add(d)
            self.refresh(); self.select_mode()
        finally:self.restoring=False
    @diag.traced
    def undo(self):
        if self.history:self.future.append(self.snapshot()); self.restore(self.history.pop())
    @diag.traced
    def redo(self):
        if self.future:self.history.append(self.snapshot()); self.restore(self.future.pop())
    def region_dialog(self, initial=None):
        dlg=QDialog(self); dlg.setWindowTitle('选择制图区域'); dlg.resize(850,620)
        layout=QVBoxLayout(dlg); name=QLineEdit(self.project_name); layout.addWidget(QLabel('项目名称')); layout.addWidget(name)
        view=QgsMapCanvas(dlg); view.setDestinationCrs(QgsCoordinateReferenceSystem('EPSG:4326')); view.setCanvasColor(QColor(self.sea)); view.setLayers([l for d,l in self.geo if d.get('visible',True)]+self.visible_base_lines()+([self.base] if self.base_visible[3] else [])); layout.addWidget(view,1)
        fields=[]; row=QHBoxLayout(); layout.addLayout(row)
        for label,value,limit in zip(('西经度','南纬度','东经度','北纬度'),initial or [73,15,136,54],[180,90,180,90]):
            row.addWidget(QLabel(label)); f=QDoubleSpinBox(); f.setDecimals(7); f.setRange(-limit,limit); f.setValue(value); row.addWidget(f); fields.append(f)
        band=QgsRubberBand(view,POLYGON); band.setColor(QColor(38,133,220,65)); band.setWidth(2)
        def values():return [f.value() for f in fields]
        def preview():
            w,so,e,n=values(); band.reset(POLYGON)
            if w<e and so<n:band.setToGeometry(QgsGeometry.fromRect(QgsRectangle(w,so,e,n)),None)
        for f in fields:f.valueChanged.connect(preview)
        from qgis.gui import QgsMapTool
        class BoxTool(QgsMapTool):
            def __init__(self):super().__init__(view); self.start=None
            def canvasPressEvent(self,event):
                if event.button()==enum(Qt,'MouseButton','LeftButton'):self.start=event.mapPoint()
            def canvasMoveEvent(self,event):
                if self.start is not None:self.draw(event.mapPoint())
            def canvasReleaseEvent(self,event):
                if self.start is not None and event.button()==enum(Qt,'MouseButton','LeftButton'):self.draw(event.mapPoint()); self.start=None
            def draw(self,end):
                a=self.start; vals=[min(a.x(),end.x()),min(a.y(),end.y()),max(a.x(),end.x()),max(a.y(),end.y())]
                for f,v in zip(fields,vals):f.setValue(v)
        box=BoxTool(); pan=QgsMapToolPan(view); navigation=Navigation(view,pan); tools=QHBoxLayout(); layout.addLayout(tools)
        for label,fn in [('框选区域',lambda:view.setMapTool(box)),('平移地图',lambda:view.setMapTool(pan)),('定位当前范围',lambda:(view.setExtent(QgsRectangle(*values())),view.refresh()))]:
            btn=QPushButton(label); btn.clicked.connect(fn); tools.addWidget(btn)
        layout.addWidget(QLabel('滚轮以鼠标为中心缩放；空格+左键或中键平移。也可直接输入边界坐标。'))
        buttons=QDialogButtonBox(enum(QDialogButtonBox,'StandardButton','Ok')|enum(QDialogButtonBox,'StandardButton','Cancel')); layout.addWidget(buttons)
        def accept():
            w,so,e,n=values()
            if not w<e or not so<n:QMessageBox.warning(dlg,'范围无效','西界必须小于东界，南界必须小于北界。'); return
            dlg.accept()
        buttons.accepted.connect(accept); buttons.rejected.connect(dlg.reject); view.setExtent(QgsRectangle(*(initial or [73,15,136,54]))); view.setMapTool(box); preview(); view.refresh()
        try:
            result=(getattr(dlg,'exec',None) or dlg.exec_)()
        finally:
            navigation.detach()
        if result!=enum(QDialog,'DialogCode','Accepted'):return None
        return name.text().strip() or '未命名地图',values()
    def update_region_mask(self):
        if not hasattr(self,'region_mask'):return
        self.region_mask.reset(POLYGON)
        if not self.region:return
        w,s,e,n=self.region; v=self.canvas.extent(); pad=max(v.width(),v.height(),1)
        outer=QgsGeometry.fromRect(QgsRectangle(min(w,v.xMinimum())-pad,min(s,v.yMinimum())-pad,max(e,v.xMaximum())+pad,max(n,v.yMaximum())+pad))
        self.region_mask.setToGeometry(outer.difference(QgsGeometry.fromRect(QgsRectangle(w,s,e,n))),None)
    def apply_region(self,result):
        self.project_name,self.region=result; self.setWindowTitle('Sector Map Studio V1.0.2 Beta — '+self.project_name); self.canvas.setExtent(QgsRectangle(*self.region)); self.update_region_mask(); self.canvas.refresh()
    def new_project(self):
        result=self.region_dialog()
        if result is None:return
        if self.items:
            yes=enum(QMessageBox,'StandardButton','Yes'); no=enum(QMessageBox,'StandardButton','No')
            if QMessageBox.question(self,'新建','清空当前绘图对象？请先保存工程。',yes|no,no)!=yes:return
        factor=self.size_setup(result[1])
        if factor is None:return
        self.restore('[]'); self.history.clear(); self.future.clear(); self.default_scale=factor; self.apply_region(result)
    def startup(self):
        if not QSettings('SectorMapStudio','Styles').value('initialized',False,type=bool):self.default_styles()
        if self.region is None:self.new_project()
    def pick_style(self,key):setattr(self,key,self.color(getattr(self,key))); self.live_style()
    def pick_font(self):
        f,ok=QFontDialog.getFont(self.font,self)
        if ok:self.font=f; self.live_style()
    def kind_changed(self,i):self.start_draw(['point','line','airway','polygon','circle','text'][i])
    def preferences(self):
        dlg=QDialog(self); dlg.setWindowTitle('首选项'); layout=QVBoxLayout(dlg)
        for title,fn in [('地图交互',self.navigation_settings),('快捷键',self.shortcut_settings),('默认绘制样式',self.default_styles)]:
            b=QPushButton(title); b.clicked.connect(fn); layout.addWidget(b)
        (getattr(dlg,'exec',None) or dlg.exec_)()
    def selected_rows(self):
        return sorted({self.list.row(item) for item in self.list.selectedItems() if 0<=self.list.row(item)<len(self.items)})
    def duplicate_layers(self):
        rows=self.selected_rows()
        if not rows:return
        copies=[copy.deepcopy(self.items[i][0]) for i in rows]; ids={d['id']:uuid.uuid4().hex for d in copies}
        self.checkpoint()
        for d in copies:
            d['id']=ids[d['id']]; d['name']=self.next_name(d['kind'])
            if d.get('bound_id') in ids:d['bound_id']=ids[d['bound_id']]
            elif d.get('bound_id'):d.pop('bound_id',None); d.pop('bound_anchor',None)
            for key in ('refs','links'):
                if key in d:d[key]={k:ids.get(v,v) for k,v in d[key].items()}
            self.add(d)
        self.list.clearSelection()
        for i in range(len(self.items)-len(copies),len(self.items)):self.list.item(i).setSelected(True)
    def precise_move(self):
        if self.mode=='chart_place':self.placement_coordinates(); return
        rows=[i for i in self.selected_rows() if not self.items[i][0].get('locked')]
        if not rows:return
        pts=[p for i in rows for p in self.items[i][0]['coords']]; cx=(min(p[0] for p in pts)+max(p[0] for p in pts))/2; cy=(min(p[1] for p in pts)+max(p[1] for p in pts))/2
        dlg=QDialog(self); dlg.setWindowTitle('精确移动'); form=QFormLayout(dlg); lat=QLineEdit(str(cy)); lon=QLineEdit(str(cx)); form.addRow('目标纬度',lat); form.addRow('目标经度',lon); form.addRow(self.coordinate_button(dlg,lat,lon)); b=QDialogButtonBox(enum(QDialogButtonBox,'StandardButton','Ok')|enum(QDialogButtonBox,'StandardButton','Cancel')); form.addRow(b); b.accepted.connect(dlg.accept); b.rejected.connect(dlg.reject)
        if not (getattr(dlg,'exec',None) or dlg.exec_)():return
        try:x,y=parse_pair(lat.text()+','+lon.text())
        except Exception as e:QMessageBox.warning(self,'坐标错误',str(e)); return
        dx,dy=x-cx,y-cy; moved={self.items[i][0]['id'] for i in rows}; changes=[]
        for i in rows:
            d=copy.deepcopy(self.items[i][0]); d['coords']=[[p[0]+dx,p[1]+dy] for p in d['coords']]
            if any(abs(p[0])>180 or abs(p[1])>90 for p in d['coords']):QMessageBox.warning(self,'移动','坐标超出范围'); return
            if d.get('center'):d['center']=[d['center'][0]+dx,d['center'][1]+dy]
            if d.get('bound_id') in moved and d.get('bound_anchor'):d['bound_anchor']=[d['bound_anchor'][0]+dx,d['bound_anchor'][1]+dy]
            if d['kind']=='airway':d['refs']={k:v for k,v in d.get('refs',{}).items() if v in moved}
            changes.append((i,d,self.build(d)))
        self.checkpoint()
        for i,d,l in changes:self.items[i]=(d,l)
        self.update_links(); self.refresh(); self.select_mode()
    def waypoint_styles(self):
        dlg=QDialog(self); dlg.setWindowTitle('航点样式'); layout=QVBoxLayout(dlg); items=QListWidget(); items.setViewMode(enum(QListView,'ViewMode','IconMode')); items.setIconSize(QSize(48,48)); items.setGridSize(QSize(130,85)); layout.addWidget(items)
        for key,title in [('FIX','空心三角'),('COMP-FIX','实心三角'),('RNAV','RNAV 航点'),('FLYOVER','飞越航点')]:
            item=QListWidgetItem(QIcon(self.symbol_file(dict(symbol=key,color='#315c91'))),title); item.setData(enum(Qt,'ItemDataRole','UserRole'),key); items.addItem(item)
        items.setCurrentRow(0); items.itemDoubleClicked.connect(lambda _:dlg.accept()); b=QDialogButtonBox(enum(QDialogButtonBox,'StandardButton','Ok')|enum(QDialogButtonBox,'StandardButton','Cancel')); layout.addWidget(b); b.accepted.connect(dlg.accept); b.rejected.connect(dlg.reject)
        if (getattr(dlg,'exec',None) or dlg.exec_)() and items.currentItem():self.symbol.setCurrentIndex(self.symbol.findData(items.currentItem().data(enum(Qt,'ItemDataRole','UserRole'))))
    def close_inline_chart(self):
        grid=getattr(self,'inline_grid',None)
        if grid is not None:self.inline_grid=None; grid.hide(); grid.deleteLater()
    def inline_chart(self,i):
        self.close_inline_chart(); d=self.items[i][0]
        if d.get('locked'):return
        grid=QTableWidget(len(d['cells']),len(d['cells'][0]),self.canvas.viewport()); self.inline_grid=grid; grid.horizontalHeader().hide(); grid.verticalHeader().hide(); grid.setStyleSheet('QTableWidget {background:white;color:#315c91;}'); grid.setMinimumSize(1,1)
        p=self.canvas.getCoordinateTransform().transform(QgsPointXY(*d['coords'][0])); w=max(90,round(d['box_w']*self.reference_unit()*d.get('chart_scale',1)/self.canvas.mapUnitsPerPixel())); h=max(45,round(d['box_h']*self.reference_unit()*d.get('chart_scale',1)/self.canvas.mapUnitsPerPixel())); grid.setGeometry(round(p.x()-w/2),round(p.y()-h/2),w,h)
        for r,row in enumerate(d['cells']):
            for c,v in enumerate(row):grid.setItem(r,c,QTableWidgetItem(str(v)))
        grid.horizontalHeader().setSectionResizeMode(enum(QHeaderView,'ResizeMode','Stretch')); grid.verticalHeader().setSectionResizeMode(enum(QHeaderView,'ResizeMode','Stretch'))
        def changed(item):
            if i>=len(self.items) or self.items[i][0]['id']!=d['id']:return
            self.checkpoint(); new=copy.deepcopy(self.items[i][0]); new['cells'][item.row()][item.column()]=item.text(); new.get('links',{}).pop(f'{item.row()},{item.column()}',None); self.items[i]=(new,self.build(new)); self.refresh()
        def pick_cell(dynamic=False):
            r,c=grid.currentRow(),grid.currentColumn()
            if r<0 or c<0:return
            grid.hide(); self.mode='coordinate_pick'; self.canvas.setMapTool(self.click); self.canvas.setFocus()
            def done(p=None):
                self.coordinate_callback=None; self.mode='select'
                if p is not None:
                    j=self.hit(p)
                    if j is not None and j>=0 and j!=i:
                        target=self.items[j][0]; self.checkpoint(); new=copy.deepcopy(self.items[i][0]); new['cells'][r][c]=target['name']; key=f'{r},{c}'; new.setdefault('links',{}).pop(key,None)
                        if dynamic:new['links'][key]=target['id']
                        self.items[i]=(new,self.build(new)); grid.blockSignals(True); grid.setItem(r,c,QTableWidgetItem(target['name'])); grid.blockSignals(False); self.refresh()
                grid.show(); grid.setFocus()
            self.coordinate_callback=done
        grid.setContextMenuPolicy(enum(Qt,'ContextMenuPolicy','CustomContextMenu'))
        def cell_menu(pos):
            menu=QMenu(grid); menu.addAction('拾取对象名称 F4',lambda:pick_cell(False)); menu.addAction('建立动态引用',lambda:pick_cell(True)); (getattr(menu,'exec',None) or menu.exec_)(grid.viewport().mapToGlobal(pos))
        grid.customContextMenuRequested.connect(cell_menu)
        from qgis.PyQt.QtGui import QKeySequence
        try:from qgis.PyQt.QtGui import QShortcut
        except ImportError:from qgis.PyQt.QtWidgets import QShortcut
        shortcut=QShortcut(QKeySequence('F4'),grid); shortcut.activated.connect(lambda:pick_cell(False))
        grid.itemChanged.connect(changed); grid.show(); grid.setFocus(); grid.setCurrentCell(0,0); self.statusBar().showMessage('双击单元格编辑 · Esc退出 · 图层属性可设置复杂样式')
    def transform_selected(self):
        rows=[self.list.row(i) for i in self.list.selectedItems()]; rows=[i for i in rows if 0<=i<len(self.items) and not self.items[i][0].get('locked')]
        if not rows:return
        dlg=QDialog(self); dlg.setWindowTitle('对象变换'); form=QFormLayout(dlg); fields=[]
        for title,value,lo,hi in [('经度偏移',0,-180,180),('纬度偏移',0,-90,90),('缩放比例 %',100,1,10000),('旋转角度',0,-360,360)]:
            w=QDoubleSpinBox(); w.setDecimals(6); w.setRange(lo,hi); w.setValue(value); form.addRow(title,w); fields.append(w)
        b=QDialogButtonBox(enum(QDialogButtonBox,'StandardButton','Ok')|enum(QDialogButtonBox,'StandardButton','Cancel')); b.accepted.connect(dlg.accept); b.rejected.connect(dlg.reject); form.addRow(b)
        if not (getattr(dlg,'exec',None) or dlg.exec_)():return
        dx,dy,f,a=[w.value() for w in fields]; f/=100; rad=math.radians(a); pts=[p for i in rows for p in self.items[i][0]['coords']]; cx=(min(p[0] for p in pts)+max(p[0] for p in pts))/2; cy=(min(p[1] for p in pts)+max(p[1] for p in pts))/2
        def move(p):
            x,y=p[0]-cx,p[1]-cy; return [cx+dx+f*(x*math.cos(rad)-y*math.sin(rad)),cy+dy+f*(x*math.sin(rad)+y*math.cos(rad))]
        changes=[]
        for i in rows:
            d=copy.deepcopy(self.items[i][0]); d['coords']=[move(p) for p in d['coords']]
            if any(abs(p[0])>180 or abs(p[1])>90 for p in d['coords']):QMessageBox.warning(self,'变换','坐标超出范围'); return
            d['rotation']=(d.get('rotation',0)-a+180)%360-180; d['size']=d.get('size',3)*f; d['width']=d.get('width',.5)*f
            if d.get('font'):
                font=QFont(); font.fromString(d['font']); font.setPointSizeF(max(.1,font.pointSizeF()*f)); d['font']=font.toString()
            if d['kind'] in ('chart_table','chart_box'):d['chart_scale']=d.get('chart_scale',1)*f
            if d['kind']=='airway':d['refs']={}
            if d['kind']=='circle':d['center']=move(d['center']); d['radius']*=f; d['minor_radius']=d.get('minor_radius',d['radius']/f)*f; d['ellipse_angle']=d.get('ellipse_angle',0)+a
            changes.append((i,d,self.build(d)))
        self.checkpoint()
        for i,d,l in changes:self.items[i]=(d,l)
        self.update_links(); self.refresh(); self.select_mode()
    def navigation_settings(self):
        dlg=QDialog(self); dlg.setWindowTitle('地图交互'); form=QFormLayout(dlg); fields={}
        for key,label,default,lo,hi in [('zoom','缩放灵敏度',35,10,150),('pan','平移灵敏度',100,25,200),('margin','范围外余量',20,0,100)]:
            w=QSpinBox(); w.setRange(lo,hi); w.setSuffix('%'); w.setValue(int(self.navigation.settings.value(key,default))); form.addRow(label,w); fields[key]=w
        tol=QSpinBox(); tol.setRange(2,40); tol.setSuffix(' px'); tol.setValue(int(self.navigation.settings.value('pick_tolerance',8))); form.addRow('点击检测容差',tol); fields['pick_tolerance']=tol
        overlap=QCheckBox('重叠时弹出选择菜单'); overlap.setChecked(self.navigation.settings.value('overlap_menu',True,type=bool)); form.addRow(overlap)
        highlight=QCheckBox('悬停高亮预览'); highlight.setChecked(self.navigation.settings.value('pick_highlight',True,type=bool)); form.addRow(highlight)
        b=QPushButton('保存'); b.clicked.connect(dlg.accept); form.addRow(b)
        if (getattr(dlg,'exec',None) or dlg.exec_)():
            for key,w in fields.items():self.navigation.settings.setValue(key,w.value())
            self.navigation.settings.setValue('overlap_menu',overlap.isChecked()); self.navigation.settings.setValue('pick_highlight',highlight.isChecked())
    def finish_escape(self):
        if getattr(self,'inline_grid',None) is not None and self.mode!='coordinate_pick':self.close_inline_chart(); self.canvas.setFocus(); return
        if self.mode=='coordinate_pick' and getattr(self,'coordinate_callback',None):self.coordinate_callback(); return
        if self.mode=='chart_place':self.select_mode(); return
        if self.mode=='chart_pick' and getattr(self,'chart_dialog',None):self.chart_pick=None; self.chart_dialog.show(); self.chart_dialog.raise_(); self.mode='select'; return
        if self.mode=='select':self.list.clearSelection(); self.select_mode(); return
        if self.mode=='pen':self.pen_finish(); return
        self.edit_index=None; self.resume_index=None; self.pending_refs={}; self.vertices.clear(); self.preview.reset(POLYGON); self.select_mode(); self.tool_label.setText('绘制结束')
    def immediate_path(self):
        pts=self.editor_points(); k=self.draw_kind
        if len(pts)<(3 if k=='polygon' else 2):return
        old=self.resume_index; refs=dict(self.pending_refs); raw=self.vertices.toPlainText(); name=self.objname.text().strip() or self.next_name(k)
        old_count=len(self.items[old][0]['coords']) if old is not None else 0
        self.edit_index=old
        try:self.commit_draw()
        except Exception as e:self.statusBar().showMessage(str(e)); return
        if old is None:
            old=next(i for i in range(len(self.items)-1,-1,-1) if self.items[i][0]['kind']==k)
        elif k=='airway' and len(pts)>old_count:
            d=self.items[old][0]; tail={**d,'coords':pts[max(0,old_count-1):]}
            for label in self.independent_labels(tail):self.add(label)
        self.resume_index=old; self.edit_index=old; self.pending_refs=refs; self.mode='editor'; self.objname.setText(name); self.vertices.setPlainText(raw); self.preview.reset(POLYGON); self.list.setCurrentRow(old); self.tool_label.setText('已保存 · 继续点击，ESC 结束'); self.canvas.setFocus()
    def next_name(self,k):
        prefix={'point':'符号','airway':'AIRWAY','polygon':'SECTOR','line':'LINE','circle':'ELLIPSE','text':'TEXT','pen':'PATH','arc':'ARC','chart_table':'表格','chart_box':'数据标识'}[k]
        used={d['name'].strip().upper() for d,l in self.items}; n=1
        while (f'{prefix} {n}' if k=='point' else f'{prefix} {n:03d}') in used:n+=1
        return (f'{prefix} {n}' if k=='point' else f'{prefix} {n:03d}')
    def name_airway(self):
        default=self.next_name('airway'); current=self.objname.text().strip()
        if current and current!=default:return True
        name,ok=QInputDialog.getText(self,'新建航路','航路名称（留空使用自动编号）',text=default)
        if not ok:return False
        self.objname.setText(name.strip() or default); return True
    def start_waypoint(self):
        self.start_draw('point'); self.show_label.setChecked(True); self.waypoint_styles()
    def symbol_library(self):
        dlg=QDialog(self); dlg.setWindowTitle('航图符号库'); dlg.resize(640,480); layout=QVBoxLayout(dlg)
        search=QLineEdit(); search.setPlaceholderText('搜索符号名称或缩写'); layout.addWidget(search)
        cat=QComboBox(); cat.addItems(['全部']+list(dict.fromkeys(c for a,b,c in SYMBOLS))); layout.addWidget(cat)
        items=QListWidget(); items.setViewMode(enum(QListView,'ViewMode','IconMode')); items.setIconSize(QSize(48,48)); items.setGridSize(QSize(150,90)); items.setResizeMode(enum(QListView,'ResizeMode','Adjust')); layout.addWidget(items)
        def rebuild(*args):
            items.clear()
            for a,b,c in SYMBOLS:
                if c=='报告点' or cat.currentText() not in ('全部',c) or search.text().lower() not in (a+' '+b).lower():continue
                item=QListWidgetItem(QIcon(self.symbol_file({'symbol':a,'color':str(QSettings('SectorMapStudio','Styles').value(a,'#315c91'))})),a+' — '+b); item.setData(enum(Qt,'ItemDataRole','UserRole'),a); items.addItem(item)
            if items.count():items.setCurrentRow(0)
        search.textChanged.connect(rebuild); cat.currentTextChanged.connect(rebuild); rebuild()
        buttons=QDialogButtonBox(enum(QDialogButtonBox,'StandardButton','Ok')|enum(QDialogButtonBox,'StandardButton','Cancel')); layout.addWidget(buttons); buttons.accepted.connect(dlg.accept); buttons.rejected.connect(dlg.reject); items.itemDoubleClicked.connect(lambda item:dlg.accept())
        if (getattr(dlg,'exec',None) or dlg.exec_)() and items.currentItem():
            key=items.currentItem().data(enum(Qt,'ItemDataRole','UserRole'))
            label,ok=QInputDialog.getText(self,'添加符号','关联标注文字（留空不创建）')
            if not ok:return
            self.begin_placement(dict(kind='point',label_text=label.strip(),name=self.next_name('point'),symbol=key,color=str(QSettings('SectorMapStudio','Styles').value(key,'#315c91')),fill='#ffffff',size=3*self.default_scale,width=.5,rotation=0,show_label=False,labels_detached=True,continuous=True))
    def symbol_file(self,d):
        import hashlib,tempfile
        raw=d.get('svg_source')
        if not raw:
            path=ROOT/'symbols'/(d['symbol']+'.svg')
            raw=path.read_text() if path.exists() else '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64"><rect x="8" y="8" width="48" height="48" fill="none" stroke="red"/><text x="24" y="42" font-size="32">?</text></svg>'
            d['svg_source']=raw
        raw=re.sub(r'param\((?:stroke|outline)\)(?:\s+#[0-9a-fA-F]+)?',QColor(d['color']).name(),raw)
        raw=re.sub(r'param\(fill\)(?:\s+#[0-9a-fA-F]+)?',QColor(d.get('fill','#ffffff')).name(),raw)
        raw=re.sub(r'param\((?:stroke|outline)-width\)(?:\s+[0-9.]+)?','1.8',raw)
        folder=Path(tempfile.gettempdir())/'SectorMapStudio-symbols'; folder.mkdir(exist_ok=True); p=folder/(hashlib.sha256(raw.encode()).hexdigest()+'.svg'); p.write_text(raw,encoding='utf8'); return str(p)
    def begin_placement(self,d):
        self.select_mode(); self.chart_pending=d; self.placement_default=copy.deepcopy(d); self.placement_fixed=False; self.mode='chart_place'; self.canvas.setMapTool(self.click); self.canvas.setFocus(); p=self.canvas.extent().center(); d['coords']=[[p.x(),p.y()]]; self.preview_table()

    def placement_coordinates(self):
        p=self.chart_pending['coords'][0]; value,ok=QInputDialog.getText(self,'精确坐标','纬度 经度（SCT / DMS / 十进制）',text=f'{p[1]:.12f},{p[0]:.12f}')
        if not ok:return
        try:q=parse_pair(value)
        except Exception as e:QMessageBox.warning(self,'坐标无效',str(e)); return
        self.chart_pending['coords']=[q]; self.placement_fixed=True; self.preview_table(); self.canvas.setFocus()

    def start_draw(self,k):
        self.resume_index=None; self.draw_kind=k; self.edit_index=None; self.pending_refs={}; self.kind.blockSignals(True); self.kind.setCurrentIndex(['point','line','airway','polygon','circle','text'].index(k)); self.kind.blockSignals(False)
        self.width.setValue(max(.05,(.35 if k=='airway' else .6)*self.default_scale)); self.marker_size.setValue(max(.5,3*self.default_scale)); self.font=default_font(12); self.font.setPointSizeF(max(1,12*self.default_scale)); self.text_size.setValue(self.font.pointSizeF())
        self.draw_color=str(QSettings('SectorMapStudio','Styles').value(k,'#315c91')); self.objname.setText(self.next_name(k)); self.vertices.clear(); self.stroke_alpha.setValue(100); self.fill_alpha.setValue(20 if k in ('polygon','circle') else 100); self.fill_on.setChecked(k!='circle'); self.rotation.setValue(0); self.draw_fill='#b8cde4' if k=='polygon' else '#ffffff'; self.mode='editor'; self.canvas.setMapTool(self.click); self.canvas.setFocus(); self.editor_dock.show(); self.tool_label.setText('新建 '+self.kind.currentText()+(' · 点击已有端点续绘（Alt 新建）' if k in ('line','airway') else '')); self.update_preview(); self.configure_fields(k)
    def resume_path(self,i,reverse=False):
        if not 0<=i<len(self.items):return
        d=self.items[i][0]
        if d['kind'] not in ('airway','line') or d.get('locked'):return
        self.list.setCurrentRow(i); self.edit_selected(); self.resume_index=i; self.mode='editor'; self.edit_index=i
        if reverse:
            pts=list(reversed(d['coords'])); self.pending_refs={len(pts)-1-int(j):v for j,v in d.get('refs',{}).items()}; self.vertices.setPlainText('\n'.join(f'{p[1]:.15g},{p[0]:.15g}' for p in pts))
        self.tool_label.setText('继续绘制 '+d['name']); self.canvas.setFocus()
    def select_mode(self):
        self.close_inline_chart()
        for key in ('table_ghost','table_grid','pen_handles','pen_anchors'):
            item=getattr(self,key,None)
            if item is not None:item.hide()
        if getattr(self,'table_preview',None) is not None:
            self.table_preview=None; self.refresh()
        if getattr(self,"mode",None)=="pen":self.pen_nodes=[]; self.pen_press=None
        if hasattr(self,'hover'):self.hover.reset(enum(Qgis,'GeometryType','Line') if hasattr(Qgis,'GeometryType') else QgsWkbTypes.LineGeometry)
        self.path_drag=None; self.vertex_mode=False; self.mode='select'; self.canvas.setMapTool(self.click); self.editor_dock.hide()
    def map_pick(self,p,button):
        if button!=enum(Qt,'MouseButton','LeftButton'):return
        k=self.draw_kind
        if k in ('point','text','circle'):
            self.edit_index=None
            if k=='text':
                name,ok=QInputDialog.getText(self,'文字','标注内容')
                if not ok or not name.strip():return
                self.objname.setText(name)
            elif k=='point':self.objname.setText(self.next_name('point'))
            self.pending_text_binding=None
            if k=='text':
                q,ref=self.snap_at(p)
                if ref:
                    self.pending_text_binding=(ref,list(q)); u=self.reference_unit(); p=QgsPointXY(q[0]+14*u,q[1]+10*u)
            self.vertices.setPlainText(f'{p.y():.15g},{p.x():.15g}')
            try:self.commit_draw()
            finally:self.pending_text_binding=None
            i=self.list.currentRow(); self.edit_selected(); self.mode='editor'; self.edit_index=i
            return
        if k in ('line','airway') and self.edit_index is None and not self.vertices.toPlainText().strip() and not (QApplication.keyboardModifiers() & enum(Qt,'KeyboardModifier','AltModifier')):
            best=self.canvas.mapUnitsPerPixel()*int(self.navigation.settings.value('pick_tolerance',8)); targets=[]
            for i,(d,l) in enumerate(self.items):
                if d['kind']!=k or d.get('locked') or not d.get('visible',True):continue
                for reverse,v in ((True,d['coords'][0]),(False,d['coords'][-1])):
                    dist=math.hypot(v[0]-p.x(),v[1]-p.y())
                    if dist<=best:targets.append((i,(i,reverse),'起点' if reverse else '终点'))
            target=self.choose_target(targets,'选择继续绘制的端点')
            if target==-1:return
            if target is not None:self.resume_path(*target); return
        if k=='airway' and self.edit_index is None and not self.vertices.toPlainText().strip():
            if not self.name_airway():return
        q,ref=self.snap_at(p,choose=True)
        if q is None:return
        pts=self.editor_points()
        if pts and math.hypot(q[0]-pts[-1][0],q[1]-pts[-1][1])<1e-10:return
        self.vertices.appendPlainText(f'{q[1]:.15g},{q[0]:.15g}')
        if k=='airway' and ref:self.pending_refs[len(self.editor_points())-1]=ref
        self.immediate_path()

    def snap_at(self,p,choose=False):
        q=[p.x(),p.y()]; ref=None
        if not self.snap_enabled.isChecked() or QApplication.keyboardModifiers() & enum(Qt,'KeyboardModifier','AltModifier'):return q,ref
        tol=self.canvas.mapUnitsPerPixel()*self.snap_distance.value(); best=tol; matches=[]
        for i,(d,l) in enumerate(self.items):
            if d.get('folder_hidden') or not d.get('visible',True):continue
            if i==getattr(self,'resume_index',None):continue
            candidates=[]
            if d['kind']=='point' and self.snap_points.isChecked(): candidates=list(d['coords'])
            elif d['kind'] in ('line','airway','polygon','circle'):
                pts=d['coords']; candidates=list(pts) if self.snap_vertices.isChecked() else []
                if self.snap_edges.isChecked():
                    edges=pts+[pts[0]] if d['kind'] in ('polygon','circle') else pts
                    for a,b in zip(edges,edges[1:]):
                        dx,dy=b[0]-a[0],b[1]-a[1]; den=dx*dx+dy*dy
                        if den:
                            t=max(0,min(1,((p.x()-a[0])*dx+(p.y()-a[1])*dy)/den)); candidates.append([a[0]+t*dx,a[1]+t*dy])
            for v in candidates:
                dist=math.hypot(v[0]-p.x(),v[1]-p.y())
                if dist<=tol:matches.append((dist,i,list(v),d.get('id') if d['kind']=='point' else None))
                if dist<best:best=dist; q=list(v); ref=d.get('id') if d['kind']=='point' else None
        if choose and matches:
            matches.sort(key=lambda a:a[0]); unique=[]; seen=set()
            for dist,i,v,r in matches:
                key=(i,tuple(v))
                if key not in seen:unique.append((i,(v,r),f'{v[1]:.5f}, {v[0]:.5f}')); seen.add(key)
            result=self.choose_target(unique,'选择吸附目标')
            if result==-1:return None,None
            if result is not None:return result
        return q,ref

    def editor_points(self):
        pts=[]
        for row in self.vertices.toPlainText().splitlines():
            row=row.partition('|')[0].strip()
            if not row:continue
            matches=[d['coords'][0] for d,l in self.items if d['kind']=='point' and d['name']==row]
            if len(matches)>1:raise ValueError('航点名称重复：'+row)
            pts.append(list(matches[0]) if matches else parse_pair(row))
        return pts
    def circle_points(self,p):
        da=QgsDistanceArea(); da.setSourceCrs(QgsCoordinateReferenceSystem('EPSG:4326'),self.project.transformContext()); da.setEllipsoid('WGS84')
        pts=[]
        for i in range(360):
            t=math.radians(i); x=self.radius.value()*math.cos(t); y=self.minor_radius.value()*math.sin(t); q=da.computeSpheroidProject(QgsPointXY(*p),math.hypot(x,y)*1852,math.atan2(y,x)+math.radians(self.ellipse_angle.value())); pts.append([q.x(),q.y()])
        if max(q[0] for q in pts)-min(q[0] for q in pts)>180:raise ValueError('暂不支持跨日期变更线圆形')
        return pts
    def update_preview(self,*args):
        try:
            pts=self.editor_points(); k=self.draw_kind
            if k=='circle' and pts:pts=self.circle_points(pts[0])
            if k in ('polygon','circle') and len(pts)>=3:
                self.preview.setToGeometry(QgsGeometry.fromPolygonXY([[QgsPointXY(*p) for p in pts+[pts[0]]]]),None)
            elif len(pts)>=2:self.preview.setToGeometry(QgsGeometry.fromPolylineXY([QgsPointXY(*p) for p in pts]),None)
            elif pts:self.preview.setToGeometry(QgsGeometry.fromPointXY(QgsPointXY(*pts[0])),None)
            else:self.preview.reset(POLYGON)
        except Exception:self.preview.reset(POLYGON)
    def commit_draw(self):
        k=self.draw_kind; pts=self.editor_points(); n=3 if k=='polygon' else 2 if k in ('line','airway') else 1
        if len(pts)<n or (n==1 and len(pts)!=1):raise ValueError('顶点数量不正确')
        if k=='polygon' and pts[0]==pts[-1]:pts.pop()
        if k=='polygon' and (len(set(map(tuple,pts)))<3 or not QgsGeometry.fromPolygonXY([[QgsPointXY(*p) for p in pts+[pts[0]]]]).isGeosValid()):raise ValueError('扇区无效或自相交')
        d=dict(kind=k,name=self.objname.text().strip() or self.next_name(k),coords=pts,color=self.draw_color,fill=self.draw_fill,width=self.width.value(),dash=self.line_style.currentText()=='dash',line_style=self.line_style.currentText(),symbol=self.symbol.currentData() or self.symbol.currentText(),font=self.font.toString(),stroke_alpha=self.stroke_alpha.value(),fill_alpha=self.fill_alpha.value(),fill_on=self.fill_on.isChecked(),rotation=self.rotation.value())
        d.update(size=self.marker_size.value(),show_label=self.show_label.isChecked())
        if getattr(self,'pending_arc_params',None):
            d['arc_params']=copy.deepcopy(self.pending_arc_params); d['arc_geometry_key']=arc_geometry_key(pts)
        if getattr(self,'pending_pen_nodes',None):
            d['pen_nodes']=self.pending_pen_nodes; d['pen_closed']=self.pending_pen_nodes[0][0]==self.pending_pen_nodes[-1][0]
        if k=='airway':
            refs={}
            for j,ref in self.pending_refs.items():
                if j<len(pts) and any(o.get('id')==ref and math.hypot(o['coords'][0][0]-pts[j][0],o['coords'][0][1]-pts[j][1])<1e-10 for o,l in self.items):refs[str(j)]=ref
            d['refs']=refs
        if k=='text' and getattr(self,'pending_text_binding',None):
            d['bound_id'],d['bound_anchor']=self.pending_text_binding
        if k=='circle':d.update(center=pts[0],radius=self.radius.value(),minor_radius=self.minor_radius.value(),ellipse_angle=self.ellipse_angle.value(),coords=self.circle_points(pts[0]))
        labels=[]
        for row in self.vertices.toPlainText().splitlines():
            coord,sep,label=row.partition('|')
            if sep and label.strip():
                q=parse_pair(coord); labels.append(dict(kind='text',name=label.strip(),coords=[q],color=self.draw_color,font=self.font.toString(),stroke_alpha=self.stroke_alpha.value()))
        if self.edit_index is not None and self.items[self.edit_index][0].get('locked'):raise ValueError('对象已锁定')
        self.checkpoint()
        if self.edit_index is None:
            d.setdefault('id',uuid.uuid4().hex); d['labels_detached']=True
            self.add(d)
            for label in self.independent_labels(d):self.add(label)
            if k=='point':self.list.setCurrentRow(next(i for i,(o,l) in enumerate(self.items) if o['id']==d['id']))
        else:
            i=self.edit_index; d={**self.items[i][0],**d}; d['visible']=self.items[i][0].get('visible',True); d['locked']=self.items[i][0].get('locked',False); self.items[i]=(d,self.build(d)); self.list.item(i).setText(d['name']); self.refresh()
        for label in labels:self.add(label)
        self.update_links(); self.refresh(); self.preview.reset(POLYGON); self.select_mode(); self.edit_index=None; self.resume_index=None; self.pending_refs={}; self.tool_label.setText('已应用；选择工具开始新建')
    def edit_selected(self):
        i=self.list.currentRow()
        if not 0<=i<len(self.items):return
        if self.items[i][0].get('airport'):
            self.airport_editor(i); return
        if self.items[i][0]['kind'] in ('chart_table','chart_box'):
            self.chart_editor(self.items[i][0]['kind'],i); return
        self.loading_props=True; d=self.items[i][0]; self.start_draw(d['kind']); self.edit_index=i; self.objname.setText(d['name']); self.draw_color=d['color']; self.draw_fill=d.get('fill','#ffffff'); self.width.setValue(d.get('width',.6)); self.dash.setChecked(d.get('dash',False)); self.line_style.setCurrentText(d.get('line_style','dash' if d.get('dash') else 'solid')); self.symbol.setCurrentIndex(max(0,self.symbol.findData(d.get('symbol','triangle'))))
        self.stroke_alpha.setValue(d.get('stroke_alpha',100)); self.fill_alpha.setValue(d.get('fill_alpha',int(d.get('opacity',.65)*100) if d['kind']=='polygon' else 100)); self.fill_on.setChecked(d.get('fill_on',d['kind']!='circle')); self.rotation.setValue(d.get('rotation',0))
        if d.get('font'):self.font.fromString(d['font'])
        self.text_size.setValue(max(1,self.font.pointSizeF()))
        self.pending_refs={int(j):v for j,v in d.get('refs',{}).items()}
        if d['kind']=='circle':self.radius.setValue(d['radius']); self.minor_radius.setValue(d.get('minor_radius',d['radius'])); self.ellipse_angle.setValue(d.get('ellipse_angle',0))
        pts=[d['center']] if d['kind']=='circle' else d['coords']; self.vertices.setPlainText('\n'.join(f'{p[1]:.15g},{p[0]:.15g}' for p in pts)); self.tool_label.setText('编辑 '+d['name']); self.marker_size.setValue(d.get('size',3)); self.show_label.setChecked(d.get('show_label',True)); self.loading_props=False; self.preview.reset(POLYGON)
    def ask(self,title,label,default=''):
        s,ok=QInputDialog.getText(self,title,label,text=default); return s if ok else None
    def palette_usage(self):
        result={}
        for d,l in self.items:
            for key in ('color','fill','label_bg'):
                c=QColor(d.get(key,''))
                if c.isValid():result.setdefault(c.name(),[]).append(d['name']+' · '+key)
            for a in d.get('cell_styles',{}).values():
                for key in ('color','bg','border'):
                    c=QColor(a.get(key,''))
                    if c.isValid():result.setdefault(c.name(),[]).append(d['name']+' · 单元格 '+key)
        return result
    def choose_color(self,default,alpha=False,parent=None):
        dlg=QDialog(parent or self); dlg.setWindowTitle('颜色与项目色库'); lay=QVBoxLayout(dlg); picker=QColorDialog(QColor(default),dlg); picker.setOption(enum(QColorDialog,'ColorDialogOption','NoButtons')); picker.setOption(enum(QColorDialog,'ColorDialogOption','DontUseNativeDialog')); picker.setOption(enum(QColorDialog,'ColorDialogOption','ShowAlphaChannel'),alpha); picker.setWindowFlags(enum(Qt,'WindowType','Widget')); lay.addWidget(picker)
        wheel=ColorWheel(picker); lay.addWidget(wheel)
        usage=self.palette_usage(); settings=QSettings('SectorMapStudio','Styles'); defaults={QColor(str(settings.value(k,'#315c91'))).name() for k in ['point','line','airway','polygon','circle','text']+[a for a,b,c in SYMBOLS]}; history=set(settings.value('history',[],type=list)); hide=QCheckBox('隐藏未使用历史颜色'); hide.setChecked(True); lay.addWidget(hide); details=QCheckBox('显示使用详情'); lay.addWidget(details); lst=QListWidget(); lay.addWidget(lst)
        def rebuild():
            lst.clear()
            for c in sorted(set(usage)|defaults|(set() if hide.isChecked() else history)):
                pix=QPixmap(28,22); pix.fill(QColor(c)); item=QListWidgetItem(QIcon(pix),c+' · '+str(len(usage.get(c,[])))+' 处'+(' · 默认样式' if c in defaults else '')+('\n'+'；'.join(usage.get(c,[])) if details.isChecked() else '')); item.setData(enum(Qt,'ItemDataRole','UserRole'),c); lst.addItem(item)
        hide.toggled.connect(rebuild); details.toggled.connect(rebuild); lst.itemClicked.connect(lambda item:picker.setCurrentColor(QColor(item.data(enum(Qt,'ItemDataRole','UserRole'))))); rebuild()
        buttons=QDialogButtonBox(enum(QDialogButtonBox,'StandardButton','Ok')|enum(QDialogButtonBox,'StandardButton','Cancel')); lay.addWidget(buttons); buttons.accepted.connect(dlg.accept); buttons.rejected.connect(dlg.reject)
        if (getattr(dlg,'exec',None) or dlg.exec_)():
            c=picker.currentColor(); settings.setValue('history',sorted(history|{c.name()})); return c
        return QColor()
    def color(self,default):
        c=self.choose_color(default); return c.name() if c.isValid() else default
    def load_base(self):
        builtin=self.basepath==str(ROOT/'data/world.geojson')
        layer=QgsVectorLayer(str(ROOT/'data/land.geojson') if builtin else self.basepath,'陆地','ogr')
        if not layer.isValid() or layer.geometryType()!=POLYGON: raise ValueError('底图必须是有效的多边形矢量文件')
        lines=[]
        if builtin:
            for filename,name in [('borders.geojson','陆地国境线'),('coast.geojson','海岸线'),('province.geojson','省界'),('maritime_marks.geojson','领海国境线')]:
                line=QgsVectorLayer(str(ROOT/'data'/filename),name,'ogr')
                if not line.isValid():raise ValueError('底图线层无法加载：'+name)
                lines.append(line)
        self.base=layer; self.base_lines=lines; self.geo_relist(); self.style_base()
    def set_province_visible(self, visible):
        self.show_province=bool(visible); self.base_visible[2]=self.show_province; self.geo_relist(); self.refresh()
    def visible_base_lines(self):
        return [l for i,l in enumerate(self.base_lines) if self.base_visible[[0,1,2,5][i]]]
    def style_base(self):
        self.base.renderer().setSymbol(QgsFillSymbol.createSimple({'color':self.land,'outline_color':self.border,'outline_width':'0.18','outline_style':'no' if self.base_lines else 'solid'}))
        for line,color,width in zip(self.base_lines,[self.border,self.coast_color,self.border,self.mark_color],['0.18','0.15','0.10','0.18']):
            line.renderer().setSymbol(QgsLineSymbol.createSimple({'line_color':color,'line_width':width}))
        self.canvas.setCanvasColor(QColor(self.sea if self.base_visible[4] else "#ffffff")); self.refresh()
    def basecolor(self,key): setattr(self,key,self.color(getattr(self,key))); self.style_base()
    def import_base(self):
        p,_=QFileDialog.getOpenFileName(self,'选择多边形底图','','Vector (*.geojson *.shp *.gpkg)')
        if p:
            old=self.basepath; self.basepath=p
            try:self.load_base()
            except Exception as e:self.basepath=old; QMessageBox.warning(self,'错误',str(e))
    def coords(self,s):
        return parse_pair(s)
    def guarded(self,fn):
        try:fn()
        except Exception as e:
            diag.error('guarded.error', e); QMessageBox.warning(self,'错误',str(e))
    def extent_dialog(self):
        result=self.region_dialog(self.region)
        if result:self.apply_region(result)
    def zoom_region(self):
        if self.region:self.canvas.setExtent(QgsRectangle(*self.region)); self.canvas.refresh()
    def point(self):
        s=self.ask('航点','纬度, 经度（十进制或度分秒）','31.25,121.5')
        if s is not None:
            def run():
                p=self.coords(s); name=self.ask('航点','名称','FIX01')
                if name is not None:self.add(dict(kind='point',name=name,coords=[p],color='#315c91',fill='#ffffff',width=1.0,symbol='triangle'))
            self.guarded(run)
    def path(self,polygon):
        names=[d['name'] for d,l in self.items if d['kind']=='point']; hint='每行一个航点名称或 纬度,经度\n已有航点：'+', '.join(names)
        s,ok=QInputDialog.getMultiLineText(self,'扇区' if polygon else '连线',hint)
        if not ok:return
        def run():
            pts=[]
            for row in s.splitlines():
                row=row.strip()
                if not row:continue
                matches=[d['coords'][0] for d,l in self.items if d['kind']=='point' and d['name']==row]
                if len(matches)>1:raise ValueError('航点名称重复：'+row)
                pts.append(matches[0] if matches else self.coords(row))
            if len(pts)<(3 if polygon else 2):raise ValueError('顶点不足')
            name=self.ask('名称','对象名称','SECTOR' if polygon else 'AIRWAY')
            if name is not None:self.add(dict(kind='polygon' if polygon else 'line',name=name,coords=pts,color='#315c91',fill='#b8cde4',width=.6,dash=False))
        self.guarded(run)
    def circle(self):
        s=self.ask('圆形','圆心 纬度,经度','31.25,121.5')
        if s is None:return
        def run():
            p=self.coords(s); r,ok=QInputDialog.getDouble(self,'圆形','半径 NM',40,.01,1000,2)
            if not ok:return
            da=QgsDistanceArea(); da.setSourceCrs(QgsCoordinateReferenceSystem('EPSG:4326'),self.project.transformContext()); da.setEllipsoid('WGS84')
            pts=[]
            for i in range(360):
                q=da.computeSpheroidProject(QgsPointXY(*p),r*1852,math.radians(i)); pts.append([q.x(),q.y()])
            if max(x[0] for x in pts)-min(x[0] for x in pts)>180:raise ValueError('V0.1 暂不支持跨日期变更线圆形')
            self.add(dict(kind='circle',name=f'{r:g} NM',coords=pts,center=p,radius=r,color='#a96e45',fill='#ffffff',width=.5,dash=True))
        self.guarded(run)
    def text(self):self.mode='text'; self.canvas.setMapTool(self.click); self.statusBar().showMessage('点击地图放置文字')
    def clicked(self,p,button):
        if self.mode=='coordinate_pick':
            if button==enum(Qt,'MouseButton','LeftButton') and getattr(self,'coordinate_callback',None):
                q,ref=self.snap_at(p); self.coordinate_callback(QgsPointXY(*q) if q else p)
            return
        if self.mode=="chart_pick":
            if button==enum(Qt,'MouseButton','LeftButton') and getattr(self,"chart_pick",None):self.chart_pick(p)
            return
        if self.mode=="chart_place":
            if button==enum(Qt,"MouseButton","LeftButton"):
                d=copy.deepcopy(self.chart_pending); q,ref=self.snap_at(p); d["coords"]=d['coords'] if self.placement_fixed else [q or [p.x(),p.y()]]; continuous=d.pop('continuous',False); self.table_preview=None; self.checkpoint(); self.add(d); self.add_symbol_label(d); self.select_mode()
                if continuous:
                    d=copy.deepcopy(d); d.pop('id',None); d['name']=self.next_name('point'); d['continuous']=True; self.begin_placement(d)
            return
        if button==enum(Qt,'MouseButton','RightButton'):
            menu=QMenu(self); coord=f'{p.y():.10f},{p.x():.10f}'
            for title,k in [('创建航点','point'),('开始线条','line'),('开始航路','airway'),('开始扇区','polygon'),('创建文字','text'),('圆心','circle')]:
                menu.addAction(title,lambda checked=False,k=k:(self.start_draw(k),self.vertices.setPlainText(coord)))
            menu.addAction('复制坐标 '+coord,lambda:QApplication.clipboard().setText(coord))
            from qgis.PyQt.QtGui import QCursor
            (getattr(menu,'exec',None) or menu.exec_)(QCursor.pos()); return
        if self.mode=='select':
            if button!=enum(Qt,'MouseButton','LeftButton'):return
            tol=self.canvas.mapUnitsPerPixel()*10; g=QgsGeometry.fromPointXY(p)
            for i in sorted(range(len(self.items)),key=lambda i: (self.items[i][0]["kind"] in ("polygon","circle"),-i)):
                d,l=self.items[i]
                if d.get('visible',True) and not d.get('locked',False) and any(f.geometry().distance(g)<=tol for f in l.getFeatures()):self.list.setCurrentRow(i); self.edit_selected(); break
            return
        if self.mode=='editor':
            self.map_pick(p,button); return
        if self.mode!='text':return
        self.mode=None; self.canvas.setMapTool(self.pan); s=self.ask('文字','标注内容')
        if s:
            font,ok=QFontDialog.getFont(default_font(12),self)
            if ok:self.add(dict(kind='text',name=s,coords=[[p.x(),p.y()]],color='#202020',font=font.toString()))
    def size_setup(self, region):
        dlg=QDialog(self); dlg.setWindowTitle('默认符号尺寸'); dlg.resize(950,680); layout=QVBoxLayout(dlg)
        layout.addWidget(QLabel('以航路点三角形为基准，在完整制图范围内选择合适的符号大小。'))
        view=QgsMapCanvas(dlg); view.setDestinationCrs(QgsCoordinateReferenceSystem('EPSG:4326')); view.setCanvasColor(QColor(self.sea)); layout.addWidget(view,1)
        slider=QSlider(enum(Qt,'Orientation','Horizontal')); slider.setRange(20,250); slider.setValue(100); label=QLabel(); layout.addWidget(label); layout.addWidget(slider)
        reset=QPushButton('恢复推荐大小'); reset.clicked.connect(lambda:slider.setValue(100)); layout.addWidget(reset)
        layout.addWidget(QLabel('滑块仅改变符号及文字尺寸，不改变地图范围。示例不会加入项目。'))
        buttons=QDialogButtonBox(enum(QDialogButtonBox,'StandardButton','Ok')|enum(QDialogButtonBox,'StandardButton','Cancel')); layout.addWidget(buttons); buttons.accepted.connect(dlg.accept); buttons.rejected.connect(dlg.reject)
        old=self.region; samples=[]; recommended=4.0
        color=str(QSettings('SectorMapStudio','Styles').value('point','#315c91'))
        def preview(*args):
            nonlocal samples
            factor=recommended*slider.value()/100; label.setText(f'默认符号大小：{slider.value()}%')
            w,s,e,n=region; p=[(w+e)/2,(s+n)/2]; font=default_font(12); font.setPointSizeF(max(1,12*factor))
            d=dict(kind='point',id='size-preview',name='SASAN',coords=[p],color=color,fill='#ffffff',size=max(.5,3*factor),symbol='triangle',width=max(.05,.6*factor),font=font.toString(),show_label=True)
            self.region=region
            try:new=[self.build(t) for t in self.independent_labels(d)]+[self.build(d)]
            finally:self.region=old
            view.setLayers(new+self.visible_base_lines()+([self.base] if self.base_visible[3] else [])); samples=new; view.setExtent(QgsRectangle(*region)); view.refresh()
        slider.valueChanged.connect(preview); preview()
        QTimer.singleShot(0,preview)
        accepted=(getattr(dlg,'exec',None) or dlg.exec_)(); view.setLayers([])
        return recommended*slider.value()/100 if accepted else None
    def calibrate_sizes(self, selected=False):
        if not self.items:return
        dlg=QDialog(self); dlg.setWindowTitle('批量尺寸校准'); form=QFormLayout(dlg)
        scope=QComboBox(); scope.addItems(['整个项目','选中图层']); scope.setCurrentIndex(int(selected)); form.addRow('范围',scope)
        checks={}
        for key,title in [('point','航点及其他符号'),('text','独立文字'),('label','航路标注'),('width','线宽及边框')]:
            c=QCheckBox(title); c.setChecked(True); form.addRow(c); checks[key]=c
        mode=QComboBox(); mode.addItems(['按比例调整','恢复项目默认尺寸']); form.addRow('方式',mode)
        factor=QSpinBox(); factor.setRange(10,300); factor.setValue(100); factor.setSuffix('%'); form.addRow('倍率',factor)
        defaults=QCheckBox('同时更新新建对象默认尺寸'); form.addRow(defaults)
        buttons=QDialogButtonBox(enum(QDialogButtonBox,'StandardButton','Ok')|enum(QDialogButtonBox,'StandardButton','Cancel')); form.addRow(buttons); buttons.accepted.connect(dlg.accept); buttons.rejected.connect(dlg.reject)
        original=list(self.items); rows={self.list.row(i) for i in self.list.selectedItems()}; airway_ids={d.get('id') for d,l in original if d['kind']=='airway'}
        def preview():
            changes=[]; f=factor.value()/100; reset=mode.currentIndex()==1
            for i,(old,l) in enumerate(original):
                if old.get('locked') or (scope.currentIndex()==1 and i not in rows):changes.append((old,l)); continue
                d=copy.deepcopy(old); k=d['kind']; label=k=='text' and d.get('parent_id') in airway_ids
                if k=='point' and not d.get('airport',{}).get('geo') and checks['point'].isChecked():d['size']=3*self.default_scale if reset else d.get('size',3)*f
                if k=='text' and checks['label' if label else 'text'].isChecked():
                    font=default_font(12); font.fromString(d.get('font',font.toString())); font.setPointSizeF(max(.1,(9 if label else 12)*self.default_scale if reset else font.pointSizeF()*f)); d['font']=font.toString()
                if k!='text' and checks['width'].isChecked():d['width']=(.35 if k=='airway' else .6)*self.default_scale if reset else d.get('width',.5)*f
                changes.append((d,self.build(d)) if d!=old else (old,l))
            self.items=changes; self.refresh()
        for c in checks.values():c.toggled.connect(preview)
        scope.currentIndexChanged.connect(preview); mode.currentIndexChanged.connect(preview); factor.valueChanged.connect(preview)
        try:accepted=(getattr(dlg,'exec',None) or dlg.exec_)(); result=list(self.items)
        finally:self.items=original; self.refresh()
        if accepted:
            self.checkpoint(); self.items=result
            if defaults.isChecked() and mode.currentIndex()==0:self.default_scale*=factor.value()/100
            self.select_mode(); self.refresh()
    def reference_unit(self):
        return abs(self.region[2]-self.region[0])/4000 if self.region else 63/4000
    def chart_svg(self,d):
        from xml.sax.saxutils import escape
        import hashlib, tempfile
        w,h=d.get('box_w',240),d.get('box_h',100); rows=d['cells']; nr=len(rows); nc=max(map(len,rows)); rh=h/nr; cw=w/nc
        c=d.get('color','#315c91'); style=d.get('box_style','矩形'); parts=[f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}">']
        bg=d.get('fill','#ffffff') if d.get('fill_on') else 'none'; stroke=d.get('width',.6)*2
        if style not in ('无框','高度限制','开放式'):
            dash=' stroke-dasharray="5 3"' if style=='虚线' else ''; rx=10 if style=='圆角' else 0
            parts.append(f'<rect x="1" y="1" width="{w-2}" height="{h-2}" rx="{rx}" fill="{bg}" stroke="{c}" stroke-width="{stroke}"{dash}/>')
        if style=='开放式':parts.append(f'<path d="M12 1 H1 V{h-1} H12 M{w-12} 1 H{w-1} V{h-1} H{w-12}" fill="none" stroke="{c}" stroke-width="{stroke}"/>')
        if style=='高度限制' and nr>1:parts.append(f'<path d="M4 {h-rh} H{w-4}" stroke="{c}"/>')
        if style=='标题栏':parts.append(f'<rect x="1" y="1" width="{w-2}" height="{rh}" fill="{c}"/>')
        for i,row in enumerate(rows):
            for j,value in enumerate(row):
                a=d.get('cell_styles',{}).get(f'{i},{j}',{}); size=a.get('size',12); color=a.get('color','#ffffff' if style=='标题栏' and i==0 else c); weight='bold' if a.get('bold') else 'normal'; family=escape(a.get('family',default_font(12).family()),{'"':'&quot;'})
                if (d['kind']=='chart_table' or style=='分栏') and style!='无框':
                    if i:parts.append(f'<path d="M0 {i*rh} H{w}" stroke="{c}" stroke-width="{stroke}"/>') if j==0 else None
                    if j and i==0:parts.append(f'<path d="M{j*cw} 0 V{h}" stroke="{c}" stroke-width="{stroke}"/>')
                if 'bg' in a:parts.append(f'<rect x="{j*cw}" y="{i*rh}" width="{cw}" height="{rh}" fill="{a["bg"]}" fill-opacity="{a.get("bg_alpha",1)}"/>')
                if 'border_width' in a:parts.append(f'<rect x="{j*cw}" y="{i*rh}" width="{cw}" height="{rh}" fill="none" stroke="{a.get("border",c)}" stroke-width="{a["border_width"]}"/>')
                if a.get('divider') and i<nr-1:parts.append(f'<path d="M{j*cw} {(i+1)*rh} h{cw}" stroke="{c}"/>')
                parts.append(f'<text x="{(j+.5)*cw}" y="{(i+.5)*rh+size*.35}" text-anchor="middle" font-family="{family}" font-size="{size}" font-weight="{weight}" fill="{color}">{escape(str(value))}</text>')
        svg=''.join(parts)+'</svg>'; folder=Path(tempfile.gettempdir())/'SectorMapStudio-chart'; folder.mkdir(exist_ok=True); p=folder/(hashlib.sha256(svg.encode()).hexdigest()+'.svg'); p.write_text(svg,encoding='utf8'); return str(p)
    def preview_table(self):
        d=self.chart_pending
        if not d.get('coords'):return
        try:
            old=getattr(self,'table_preview',None); layer=self.build(copy.deepcopy(d)); layer.setOpacity(.5); self.table_preview=layer
            self.canvas.setLayers([layer]+[l for l in self.canvas.layers() if l is not old]); self.canvas.refresh()
        except Exception as e:self.statusBar().showMessage(str(e)); return
        self.statusBar().showMessage('左键/Enter确认 · 滚轮调整大小 · D恢复尺寸 · C输入坐标 · R旋转 · Esc取消')
    def chart_editor(self,kind,index=None):
        if kind=='chart_table' and index is None:
            dlg=QDialog(self); dlg.setWindowTitle('新建表格'); form=QFormLayout(dlg); r=QSpinBox(); c=QSpinBox(); r.setRange(1,100); c.setRange(1,30); r.setValue(5); c.setValue(3); form.addRow('行数',r); form.addRow('列数',c)
            b=QDialogButtonBox(enum(QDialogButtonBox,'StandardButton','Ok')|enum(QDialogButtonBox,'StandardButton','Cancel')); form.addRow(b); b.accepted.connect(dlg.accept); b.rejected.connect(dlg.reject)
            if not (getattr(dlg,'exec',None) or dlg.exec_)():return
            pending=dict(kind=kind,name=self.next_name(kind),color='#315c91',fill='#ffffff',fill_on=False,width=.6,box_w=c.value()*80,box_h=r.value()*25,cells=[['']*c.value() for _ in range(r.value())],cell_styles={},links={},chart_scale=getattr(self,'default_scale',1)); self.begin_placement(pending); return

        if index is not None and self.items[index][0].get('locked'):return
        d=copy.deepcopy(self.items[index][0]) if index is not None else dict(kind=kind,name=('表格' if kind=='chart_table' else '数据标识')+' '+str(1+sum(o['kind']==kind for o,l in self.items)),color='#315c91',fill='#ffffff',fill_on=True,width=.6,box_w=240,box_h=100,cells=[['航点','航路','高度'],['','','']] if kind=='chart_table' else [['SECTOR'],['FL 660'],['FL 285']],cell_styles={},links={})
        dlg=QDialog(self); dlg.setWindowTitle(d['name']); dlg.resize(560,420); lay=QVBoxLayout(dlg); grid=QTableWidget(len(d['cells']),len(d['cells'][0])); lay.addWidget(grid)
        for i,row in enumerate(d['cells']):
            for j,v in enumerate(row):grid.setItem(i,j,QTableWidgetItem(str(v)))
        controls=QHBoxLayout(); lay.addLayout(controls)
        def button(title,fn):
            b=QPushButton(title); controls.addWidget(b); b.clicked.connect(fn); return b
        button('添加行',lambda:grid.insertRow(grid.rowCount()))
        button('添加列',lambda:grid.insertColumn(grid.columnCount()))
        def style_cell():
            i,j=grid.currentRow(),grid.currentColumn()
            if i<0:return
            a=d['cell_styles'].setdefault(f'{i},{j}',{}); font=default_font(a.get('size',12)); font.setFamily(a.get('family',font.family())); font.setBold(a.get('bold',False)); font,ok=QFontDialog.getFont(font,dlg)
            if ok:a.update(size=font.pointSizeF(),family=font.family(),bold=font.bold())
            color=self.choose_color(a.get('color',d['color']),parent=dlg)
            if color.isValid():a['color']=color.name()
        button('单元格字体/颜色',style_cell)
        def cell_background():
            i,j=grid.currentRow(),grid.currentColumn()
            if i<0 or j<0:return
            a=d['cell_styles'].setdefault(f'{i},{j}',{}); col=self.choose_color(a.get('bg','#ffffff'),True,dlg)
            if col.isValid():a.update(bg=col.name(),bg_alpha=col.alphaF())
        button('背景/透明度',cell_background)
        def cell_border():
            i,j=grid.currentRow(),grid.currentColumn()
            if i<0 or j<0:return
            a=d['cell_styles'].setdefault(f'{i},{j}',{}); col=self.choose_color(a.get('border',d['color']),parent=dlg)
            if col.isValid():a['border']=col.name()
            v,ok=QInputDialog.getDouble(dlg,'边框','粗细',a.get('border_width',1),0,10,2)
            if ok:a['border_width']=v
        button('边框颜色/粗细',cell_border)
        button('下方分隔线',lambda:d['cell_styles'].setdefault(f'{grid.currentRow()},{grid.currentColumn()}',{}).update(divider=True))
        form=QFormLayout(); lay.addLayout(form); style=QComboBox(); style.addItems(['矩形','圆角','虚线','无框','高度限制','开放式','分栏','标题栏']); style.setCurrentText(d.get('box_style','矩形')); form.addRow('边框',style)
        dims=[]
        for key,title in [('box_w','宽度'),('box_h','高度')]:
            b=QSpinBox(); b.setRange(20,4000); b.setValue(int(d[key])); form.addRow(title,b); dims.append(b)
        auto=QCheckBox('自动适应内容'); auto.setChecked(d.get('auto_size',index is None and kind=='chart_box')); lay.addWidget(auto)
        grid.horizontalHeader().setSectionResizeMode(enum(QHeaderView,'ResizeMode','Stretch'))
        def picked(p):
            i,j=grid.currentRow(),grid.currentColumn()
            if i<0 or j<0:return
            index=self.choose_target([(n,n,'') for n in self.pick_candidates(p,locked=True)],'选择表格航点')
            if index is None or index==-1:return
            o=self.items[index][0]
            grid.setItem(i,j,QTableWidgetItem(o['name'])); key=f'{i},{j}'; d['links'].pop(key,None)
            if QMessageBox.question(dlg,'引用方式','是否随对象名称动态更新？')==enum(QMessageBox,'StandardButton','Yes'):d['links'][key]=o['id']
            self.chart_pick=None; self.mode='select'; dlg.show(); dlg.raise_(); grid.setCurrentCell(i,j)
        def begin_pick():
            if grid.currentRow()<0:return
            self.chart_pick=picked; self.mode='chart_pick'; self.canvas.setMapTool(self.click); dlg.hide(); self.canvas.setFocus(); self.statusBar().showMessage('点击地图对象填入单元格 · Esc返回表格')
        button('拾取对象 F4',begin_pick)
        grid.setContextMenuPolicy(enum(Qt,'ContextMenuPolicy','CustomContextMenu'))
        def cell_menu(pos):
            m=QMenu(grid); m.addAction('从地图拾取对象',begin_pick); m.addAction('字体与颜色',style_cell); m.addAction('背景与透明度',cell_background); m.addAction('边框',cell_border); (getattr(m,'exec',None) or m.exec_)(grid.viewport().mapToGlobal(pos))
        grid.customContextMenuRequested.connect(cell_menu)
        from qgis.PyQt.QtGui import QKeySequence
        try:from qgis.PyQt.QtGui import QShortcut
        except ImportError:from qgis.PyQt.QtWidgets import QShortcut
        shortcut=QShortcut(QKeySequence('F4'),dlg); shortcut.activated.connect(begin_pick)
        buttons=QDialogButtonBox(enum(QDialogButtonBox,'StandardButton','Ok')|enum(QDialogButtonBox,'StandardButton','Cancel')); lay.addWidget(buttons)
        def done():
            d['cells']=[[grid.item(i,j).text() if grid.item(i,j) else '' for j in range(grid.columnCount())] for i in range(grid.rowCount())]; d['box_style']=style.currentText(); d['box_w'],d['box_h']=[b.value() for b in dims]; d['auto_size']=auto.isChecked(); self.chart_pick=None
            if auto.isChecked():
                widths=[0]*grid.columnCount(); heights=[]
                for i,row in enumerate(d['cells']):
                    hh=0
                    for j,v in enumerate(row):
                        a=d['cell_styles'].get(f'{i},{j}',{}); f=default_font(12); f.setPixelSize(max(1,round(a.get('size',12)))); f.setFamily(a.get('family',f.family())); f.setBold(a.get('bold',False)); m=QFontMetricsF(f); widths[j]=max(widths[j],m.horizontalAdvance(v)+f.pixelSize()); hh=max(hh,m.height()*1.2)
                    heights.append(hh)
                d['box_w']=max(20,math.ceil(sum(widths))); d['box_h']=max(20,math.ceil(sum(heights)))
            if index is None:self.begin_placement(d)
            else:self.checkpoint(); self.items[index]=(d,self.build(d)); self.select_mode(); self.refresh()
            dlg.accept()
        buttons.accepted.connect(done); buttons.rejected.connect(dlg.reject)
        def closed(result):
            self.chart_pick=None
            if not result:self.select_mode()
        dlg.finished.connect(closed); self.chart_dialog=dlg; dlg.show()
    def default_styles(self):
        settings=QSettings('SectorMapStudio','Styles'); dlg=QDialog(self); dlg.setWindowTitle('绘制样式与色库'); dlg.resize(650,560); lay=QVBoxLayout(dlg); lst=QListWidget(); lst.setSelectionMode(enum(QAbstractItemView,'SelectionMode','ExtendedSelection')); lst.setIconSize(QSize(48,36)); lay.addWidget(lst); keys=['point','airway','line','polygon','circle','text','airport','chart_table','chart_box']+[a for a,b,c in SYMBOLS]; names=['航点','航路','线条','扇区','圆形','文字','机场','表格','数据标识']+[b for a,b,c in SYMBOLS]; colors={k:str(settings.value(k,'#315c91')) for k in keys}
        def icon(k):
            pix=QPixmap(48,36); pix.fill(QColor('#f4f3eb')); p=QPainter(pix); p.setRenderHint(enum(QPainter,'RenderHint','Antialiasing'),True); p.setPen(QPen(QColor(colors[k]),2))
            if k in {a for a,b,c in SYMBOLS}:
                from qgis.PyQt.QtSvg import QSvgRenderer
                from qgis.PyQt.QtCore import QRectF
                from qgis.PyQt.QtCore import QByteArray
                raw=(ROOT/'symbols'/(k+'.svg')).read_text(); raw=re.sub(r'param\((?:stroke|outline)\)(?:\s+#[0-9a-fA-F]+)?',colors[k],raw); raw=re.sub(r'param\(fill\)(?:\s+#[0-9a-fA-F]+)?',colors[k],raw); raw=re.sub(r'param\((?:stroke|outline)-width\)(?:\s+[0-9.]+)?','2.5',raw)
                renderer=QSvgRenderer(QByteArray(raw.encode('utf-8')))
                if renderer.isValid():renderer.render(p,QRectF(5,2,38,32))
                else:p.drawText(5,24,k[:5])
            elif k=='point':p.drawLine(24,5,10,30); p.drawLine(10,30,38,30); p.drawLine(38,30,24,5)
            elif k in ('line','airway'):p.drawLine(3,28,45,8)
            elif k in ('circle','airport'):p.drawEllipse(9,3,30,30)
            elif k=='text':p.drawText(4,24,'ABC')
            else:p.drawRect(5,5,38,26)
            p.end(); return QIcon(pix)
        for k,n in zip(keys,names):lst.addItem(QListWidgetItem(icon(k),n))
        def change():
            rows=[lst.row(i) for i in lst.selectedItems()]
            if not rows:return
            c=self.choose_color(colors[keys[rows[0]]],parent=dlg)
            if c.isValid():
                for r in rows:colors[keys[r]]=c.name(); lst.item(r).setIcon(icon(keys[r]))
        b=QPushButton('修改选中颜色（支持多选）'); b.clicked.connect(change); lay.addWidget(b); b=QPushButton('全选'); b.clicked.connect(lst.selectAll); lay.addWidget(b); apply=QCheckBox('同时修改当前项目中选中类型的已有对象'); lay.addWidget(apply); buttons=QDialogButtonBox(enum(QDialogButtonBox,'StandardButton','Ok')|enum(QDialogButtonBox,'StandardButton','Cancel')); lay.addWidget(buttons); buttons.accepted.connect(dlg.accept); buttons.rejected.connect(dlg.reject)
        if (getattr(dlg,'exec',None) or dlg.exec_)():
            for k,c in colors.items():settings.setValue(k,c)
            settings.setValue('initialized',True)
            if apply.isChecked():
                selected={keys[lst.row(i)] for i in lst.selectedItems()}; self.checkpoint()
                for i,(d,l) in enumerate(self.items):
                    k='airport' if d.get('airport') else d.get('symbol') if d.get('symbol') in colors else d['kind']
                    if k in selected and not d.get('locked'):d=copy.deepcopy(d); d['color']=colors[k]; self.items[i]=(d,self.build(d))
                self.refresh()
    def corridor_editor(self,index=None):
        if isinstance(index,bool) or index is None:index=self.list.currentRow()
        if not 0<=index<len(self.items) or self.items[index][0]['kind']!='airway':
            QMessageBox.information(self,'航路走廊','先绘制或选择一条航路，再设置走廊。'); return
        old=self.items[index][0]
        if old.get('locked'):return
        d=copy.deepcopy(old); cfg=d.get('corridor',{}); dlg=QDialog(self); dlg.setWindowTitle('航路走廊'); form=QFormLayout(dlg)
        mode=QComboBox(); mode.addItems(['普通航路','双侧边界','走廊填充']); mode.setCurrentIndex(cfg.get('mode',0)); form.addRow('模式',mode)
        fields=[]
        for key,title in [('left','左侧宽度 NM'),('right','右侧宽度 NM')]:
            w=QDoubleSpinBox(); w.setRange(0,500); w.setDecimals(3); w.setValue(cfg.get(key,5)); form.addRow(title,w); fields.append(w)
        center=QCheckBox('显示中心线'); center.setChecked(cfg.get('center',True)); form.addRow(center)
        alpha=QSpinBox(); alpha.setRange(0,100); alpha.setValue(cfg.get('alpha',15)); form.addRow('填充不透明度 %',alpha)
        color=QLineEdit(cfg.get('color',d['color'])); form.addRow('边界颜色',color); fill=QLineEdit(cfg.get('fill',d['color'])); form.addRow('填充颜色',fill)
        dash=QComboBox(); dash.addItems(['solid','dash','dot']); dash.setCurrentText(cfg.get('dash','dash')); form.addRow('边界线型',dash)
        b=QDialogButtonBox(enum(QDialogButtonBox,'StandardButton','Ok')|enum(QDialogButtonBox,'StandardButton','Cancel')); form.addRow(b); b.accepted.connect(dlg.accept); b.rejected.connect(dlg.reject)
        if not (getattr(dlg,'exec',None) or dlg.exec_)():return
        if not QColor(color.text()).isValid() or not QColor(fill.text()).isValid():QMessageBox.warning(self,'走廊','颜色无效'); return
        d['corridor']=dict(mode=mode.currentIndex(),left=fields[0].value(),right=fields[1].value(),center=center.isChecked(),alpha=alpha.value(),color=color.text(),fill=fill.text(),dash=dash.currentText())
        try:
            if mode.currentIndex():self.corridor_layer(d)
            layer=self.build(d)
        except Exception as e:QMessageBox.warning(self,'走廊',str(e)); return
        self.checkpoint(); self.items[index]=(d,layer); self.refresh()
    def corridor_layer(self,d):
        cfg=d['corridor']; pts=d['coords']; lon=sum(p[0] for p in pts)/len(pts); lat=sum(p[1] for p in pts)/len(pts)
        if max(p[0] for p in pts)-min(p[0] for p in pts)>180:raise ValueError('暂不支持跨日期变更线走廊')
        crs=QgsCoordinateReferenceSystem.fromProj(f'+proj=aeqd +lat_0={lat} +lon_0={lon} +datum=WGS84 +units=m +no_defs'); wgs=QgsCoordinateReferenceSystem('EPSG:4326'); tx=QgsCoordinateTransform(wgs,crs,self.project)
        da=QgsDistanceArea(); da.setSourceCrs(wgs,self.project.transformContext()); da.setEllipsoid('WGS84'); dense=[]
        for a,b in zip(pts,pts[1:]):
            p,q=QgsPointXY(*a),QgsPointXY(*b); length=da.measureLine(p,q); bearing=da.bearing(p,q); n=max(1,math.ceil(length/10000)); dense.extend(da.computeSpheroidProject(p,length*j/n,bearing) for j in range(n))
        dense.append(QgsPointXY(*pts[-1])); line=QgsGeometry.fromPolylineXY(dense); line.transform(tx)
        side=lambda name: enum(Qgis,'BufferSide',name) if hasattr(Qgis,'BufferSide') else getattr(QgsGeometry,'Side'+name)
        join=enum(Qgis,'JoinStyle','Round') if hasattr(Qgis,'JoinStyle') else QgsGeometry.JoinStyleRound
        polys=[line.singleSidedBuffer(cfg[k]*1852,12,side(n),join,2) for k,n in [('left','Left'),('right','Right')] if cfg[k]>0]
        if not polys:return None
        geom=QgsGeometry.unaryUnion(polys); geom.transform(QgsCoordinateTransform(crs,wgs,self.project)); geom.convertToMultiType()
        layer=QgsVectorLayer('MultiPolygon?crs=EPSG:4326',d['name']+' 走廊','memory'); f=QgsFeature(); f.setGeometry(geom); layer.dataProvider().addFeatures([f]); layer.updateExtents()
        sym=QgsFillSymbol.createSimple({'color':rgba(cfg['fill'],cfg['alpha']),'style':'solid' if cfg['mode']==2 else 'no','outline_color':rgba(cfg['color'],100),'outline_width':str(d.get('width',.5)*self.reference_unit()*3),'outline_style':cfg['dash']}); sym.setOutputUnit(enum(Qgis,'RenderUnit','MapUnits') if hasattr(Qgis,'RenderUnit') else QgsUnitTypes.RenderMapUnits); layer.renderer().setSymbol(sym); return layer
    def airport_editor(self,index=None):
        if isinstance(index,bool):index=None
        old=self.items[index][0] if index is not None else None
        if old and old.get('locked'):return
        d=copy.deepcopy(old) if old else dict(kind='point',name=self.next_name('point'),color='#28577e',fill='#ffffff',size=8*self.default_scale,width=.5,rotation=0,show_label=False,labels_detached=True)
        cfg=d.get('airport',{}); dlg=QDialog(self); dlg.setWindowTitle('机场与跑道'); dlg.resize(650,420); lay=QVBoxLayout(dlg); form=QFormLayout(); lay.addLayout(form)
        name=QLineEdit(d['name']); form.addRow('名称 / ICAO',name); style=QComboBox(); style.addItems(['纯跑道构型（无外框）','圆形机场（白色跑道）','跑道轮廓（中心线）']); style.setCurrentIndex(cfg.get('style',0)); form.addRow('风格',style)
        geo=QCheckBox('实际地理比例（以下尺寸及偏移使用米）'); geo.setChecked(cfg.get('geo',False)); form.addRow(geo)
        color=QLineEdit(d['color']); cb=QPushButton('选择颜色'); cb.clicked.connect(lambda:color.setText(self.color(color.text()))); form.addRow('颜色',color); form.addRow(cb); size=QDoubleSpinBox(); size.setRange(.1,500); size.setValue(d['size']); form.addRow('非比例符号大小',size)
        grid=QTableWidget(0,5); grid.setHorizontalHeaderLabels(['方向 °','长度','宽度','东向偏移','北向偏移']); lay.addWidget(grid)
        def addrow(values):
            i=grid.rowCount(); grid.insertRow(i)
            for j,v in enumerate(values):grid.setItem(i,j,QTableWidgetItem(str(v)))
        for row in cfg.get('rows',[[0,100,10,-20,0],[0,85,10,20,25]]):addrow(row)
        controls=QHBoxLayout(); lay.addLayout(controls)
        for title,fn in [('添加跑道',lambda:addrow([0,100,10,0,0])),('复制跑道',lambda:addrow([grid.item(grid.currentRow(),j).text() for j in range(5)]) if grid.currentRow()>=0 else None),('删除跑道',lambda:grid.removeRow(grid.currentRow()) if grid.currentRow()>=0 else None)]:
            b=QPushButton(title); controls.addWidget(b); b.clicked.connect(fn)
        preview=QLabel(); preview.setMinimumHeight(140); lay.addWidget(preview)
        def redraw(*args):
            try:
                rows=[[float(grid.item(i,j).text()) for j in range(5)] for i in range(grid.rowCount())]; temp=dict(d,color=color.text(),airport=dict(rows=rows,style=style.currentIndex(),geo=False)); preview.setPixmap(QIcon(self.airport_svg(temp)).pixmap(140,140))
            except Exception:preview.clear()
        grid.cellChanged.connect(redraw); style.currentIndexChanged.connect(redraw); color.textChanged.connect(redraw); redraw()
        lay.addWidget(QLabel('非比例模式使用相对尺寸；实际比例模式请输入米。方向为真航向。'))
        buttons=QDialogButtonBox(enum(QDialogButtonBox,'StandardButton','Ok')|enum(QDialogButtonBox,'StandardButton','Cancel')); lay.addWidget(buttons); buttons.accepted.connect(dlg.accept); buttons.rejected.connect(dlg.reject)
        if not (getattr(dlg,'exec',None) or dlg.exec_)():return
        try:
            rows=[[float(grid.item(i,j).text()) for j in range(5)] for i in range(grid.rowCount())]
            if not rows or any(not all(math.isfinite(v) for v in r) or r[1]<=0 or r[2]<=0 for r in rows) or not QColor(color.text()).isValid():raise ValueError('跑道尺寸或颜色无效')
            if geo.isChecked() and style.currentIndex()==1:raise ValueError('圆形机场请选择非比例模式')
        except Exception as e:QMessageBox.warning(self,'机场',str(e)); return
        d.update(name=name.text().strip() or d['name'],color=color.text(),size=size.value(),airport=dict(rows=rows,style=style.currentIndex(),geo=geo.isChecked()))
        if index is None:self.begin_placement(d)
        else:self.checkpoint(); self.items[index]=(d,self.build(d)); self.list.item(index).setText(d['name']); self.refresh()
    def airport_svg(self,d):
        import hashlib,tempfile
        cfg=d['airport']; rows=cfg['rows']; style=cfg['style']; c=QColor(d['color']).name(); extent=max(math.hypot(x,y)+math.hypot(l,w)/2 for a,l,w,x,y in rows)*1.12; extent=max(1,extent); parts=[f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{-extent} {-extent} {2*extent} {2*extent}" width="256" height="256">']
        if style==1:parts.append(f'<circle r="{extent}" fill="{c}"/>')
        for a,l,w,x,y in rows:
            parts.append(f'<g transform="translate({x} {-y}) rotate({a})"><rect x="{-w/2}" y="{-l/2}" width="{w}" height="{l}" fill="{"white" if style==1 else c}"/>')
            if style==2:parts.append(f'<path d="M0 {-l*.45} V{l*.45}" stroke="white" stroke-width="{w*.2}"/>')
            parts.append('</g>')
        svg=''.join(parts)+'</svg>'; folder=Path(tempfile.gettempdir())/'SectorMapStudio-airport'; folder.mkdir(exist_ok=True); p=folder/(hashlib.sha256(svg.encode()).hexdigest()+'.svg'); p.write_text(svg,encoding='utf8'); return str(p)
    def airport_geo(self,d):
        origin=QgsPointXY(*d['coords'][0]); da=QgsDistanceArea(); da.setSourceCrs(QgsCoordinateReferenceSystem('EPSG:4326'),self.project.transformContext()); da.setEllipsoid('WGS84'); polygons=[]
        rot=math.radians(d.get('rotation',0))
        for a,l,w,x,y in d['airport']['rows']:
            angle=math.radians(a)+rot; x,y=x*math.cos(rot)+y*math.sin(rot),-x*math.sin(rot)+y*math.cos(rot); ring=[]
            for u,v in [(-w/2,-l/2),(w/2,-l/2),(w/2,l/2),(-w/2,l/2),(-w/2,-l/2)]:
                east=x+u*math.cos(angle)+v*math.sin(angle); north=y-u*math.sin(angle)+v*math.cos(angle); ring.append(da.computeSpheroidProject(origin,math.hypot(east,north),math.atan2(east,north)))
            polygons.append([ring])
        layer=QgsVectorLayer('MultiPolygon?crs=EPSG:4326',d['name'],'memory'); f=QgsFeature(); f.setGeometry(QgsGeometry.fromMultiPolygonXY(polygons)); layer.dataProvider().addFeatures([f]); layer.updateExtents(); sym=QgsFillSymbol.createSimple({'color':d['color'],'outline_style':'no'}); layer.renderer().setSymbol(sym); return layer
    def build(self,d):
        if d.get('arc_params') and d.get('arc_geometry_key')!=arc_geometry_key(d['coords']):
            d.pop('arc_params',None); d.pop('arc_geometry_key',None)
        if d.get('airport') and d['airport'].get('geo'):return self.airport_geo(d)

        if d['kind'] in ('chart_table','chart_box'):
            layer=QgsVectorLayer("Point?crs=EPSG:4326",d["name"],"memory"); f=QgsFeature(); f.setGeometry(QgsGeometry.fromPointXY(QgsPointXY(*d["coords"][0]))); layer.dataProvider().addFeatures([f]); layer.updateExtents(); sym=QgsMarkerSymbol(); sl=QgsSvgMarkerSymbolLayer.create({"name":self.chart_svg(d),"size":str(d["box_w"]*self.reference_unit()*d.get("chart_scale",1)),"angle":str(d.get("rotation",0))}); sym.changeSymbolLayer(0,sl); sym.setOutputUnit(enum(Qgis,"RenderUnit","MapUnits") if hasattr(Qgis,"RenderUnit") else QgsUnitTypes.RenderMapUnits); layer.renderer().setSymbol(sym); return layer
        k=d['kind']; typ='Point' if k in ('point','text') else 'LineString' if k in ('line','airway') else 'Polygon'; layer=QgsVectorLayer(typ+'?crs=EPSG:4326&field=name:string',d['name'],'memory'); pts=[QgsPointXY(*p) for p in d['coords']]; f=QgsFeature(layer.fields()); f.setAttributes([d['name']]); f.setGeometry(QgsGeometry.fromPointXY(pts[0]) if typ=='Point' else QgsGeometry.fromPolylineXY(pts) if typ=='LineString' else QgsGeometry.fromPolygonXY([pts+[pts[0]]]))
        layer.dataProvider().addFeatures([f]); layer.updateExtents(); c=rgba(d['color'],d.get('stroke_alpha',100)); fill=rgba(d.get('fill','#ffffff'),d.get('fill_alpha',int(d.get('opacity',.65)*100) if k=='polygon' else 100)); u=self.reference_unit(); w=str(d.get('width',.5)*u*3); dash=d.get('line_style','dash' if d.get('dash') else 'solid')
        if typ=='Point':
            sym=QgsMarkerSymbol.createSimple({'name':d.get('symbol','circle'),'color':fill,'outline_color':c,'outline_width':w,'angle':str(d.get('rotation',0)),'size':str(d.get('size',3)*u*3) if k=='point' else '0'})
            if d.get('airport'):
                sl=QgsSvgMarkerSymbolLayer.create({'name':self.airport_svg(d),'size':str(d.get('size',8)*u*3),'angle':str(d.get('rotation',0))}); sym.changeSymbolLayer(0,sl)
            if k=='point' and not d.get('airport') and d.get('symbol') in {a for a,b,c in SYMBOLS}:
                sl=QgsSvgMarkerSymbolLayer.create({'name':self.symbol_file(d),'size':str(d.get('size',3)*u*3), 'color':fill,'outline_color':c,'outline_width':w,'angle':str(d.get('rotation',0))}); sym.changeSymbolLayer(0,sl)
            if k=='text':
                sym=QgsMarkerSymbol.createSimple({'name':'circle','size':'0','color':'0,0,0,0','outline_color':'0,0,0,0','outline_style':'no'})
            settings=QgsPalLayerSettings(); settings.fieldName='name'; fmt=QgsTextFormat(); font=default_font(10)
            if d.get('font'):font.fromString(d['font'])
            if k=='text':
                settings.placement=enum(QgsPalLayerSettings,'Placement','OverPoint')
                props=QgsPropertyCollection(); props.setProperty(enum(QgsPalLayerSettings,'Property','LabelRotation'),QgsProperty.fromValue(d.get('rotation',0))); settings.setDataDefinedProperties(props)
            fmt.setFont(font); fmt.setSizeUnit(enum(Qgis,'RenderUnit','MapUnits') if hasattr(Qgis,'RenderUnit') else QgsUnitTypes.RenderMapUnits); fmt.setSize(max(1,font.pointSizeF())*u); fmt.setColor(QColor(d['color'])); fmt.setOpacity(d.get('stroke_alpha',100)/100)
            if d.get('boxed'):
                bg=QgsTextBackgroundSettings(); bg.setEnabled(True); bg.setFillColor(QColor(d.get('label_bg','#ffffff'))); bg.setStrokeColor(QColor(d['color'])); bg.setStrokeWidth(.315*u); bg.setSize(QSizeF(1.2*u,.55*u)); bg.setSizeUnit(enum(Qgis,'RenderUnit','MapUnits')); bg.setStrokeWidthUnit(enum(Qgis,'RenderUnit','MapUnits')); fmt.setBackground(bg)
            settings.setFormat(fmt)
            if hasattr(settings, 'setPlacementSettings') and hasattr(settings, 'placementSettings'):
                placement=settings.placementSettings()
                if hasattr(placement, 'setOverlapHandling') and hasattr(Qgis, 'LabelOverlapHandling'):
                    placement.setOverlapHandling(Qgis.LabelOverlapHandling.AllowOverlapIfRequired); settings.setPlacementSettings(placement)
            elif hasattr(settings, 'displayAll'): settings.displayAll=True
            props=settings.dataDefinedProperties(); props.setProperty(enum(QgsPalLayerSettings,'Property','AlwaysShow'),QgsProperty.fromValue(True)); settings.setDataDefinedProperties(props)
            layer.setLabeling(QgsVectorLayerSimpleLabeling(settings)); layer.setLabelsEnabled(k=='text')
        elif typ=='LineString':
            sym=QgsLineSymbol.createSimple({'line_color':c,'line_width':w,'line_style':dash})
            if k=='airway':
                settings=QgsPalLayerSettings(); settings.fieldName='name'; settings.placement=enum(QgsPalLayerSettings,'Placement','Line'); fmt=QgsTextFormat(); font=default_font(10); font.fromString(d.get("font",font.toString())); fmt.setFont(font); fmt.setSize(font.pointSizeF()); fmt.setColor(QColor(d['color'])); fmt.setOpacity(d.get('stroke_alpha',100)/100); settings.setFormat(fmt); layer.setLabeling(QgsVectorLayerSimpleLabeling(settings)); layer.setLabelsEnabled(False)
        else:sym=QgsFillSymbol.createSimple({'color':fill,'style':'solid' if d.get('fill_on',k!='circle') else 'no','outline_color':c,'outline_width':w,'outline_style':dash})
        unit=enum(Qgis,'RenderUnit','MapUnits') if hasattr(Qgis,'RenderUnit') else QgsUnitTypes.RenderMapUnits
        sym.setOutputUnit(unit)
        for sl in sym.symbolLayers():
            sl.setOutputUnit(unit)
            if dash!='solid' and hasattr(sl,'setCustomDashVector'):
                patterns={'dash':[4,2],'dot':[1,2],'dash dot':[4,2,1,2],'dash dot dot':[4,2,1,2,1,2]}
                if dash in patterns:
                    sl.setCustomDashVector([float(w)*v for v in patterns[dash]]); sl.setCustomDashPatternUnit(unit); sl.setUseCustomDashPattern(True)
        layer.renderer().setSymbol(sym)
        if hasattr(layer.renderer(),'setReferenceScale'):layer.renderer().setReferenceScale(-1)
        return layer
    def add_symbol_label(self,d):
        if not d.get('label_text'):return
        q=d['coords'][0]; u=self.reference_unit(); label=dict(kind='text',name=d['label_text'],coords=[[q[0]+14*u,q[1]+10*u]],font=default_font(max(1,round(8*self.default_scale))).toString(),color=d['color'],bound_id=d['id'],bound_anchor=list(q)); self.add(label)

    def independent_labels(self,d):
        k=d['kind']; pts=d['coords']; result=[]
        if k not in ('point','airway') or not d.get('show_label',True):return result
        font=QFont(); font.fromString(d.get('font',default_font(10).toString()))
        anchors=[]
        font.setPointSizeF(max(1,font.pointSizeF()*(.49 if k=='airway' else .60)))
        if k=='point':
            u=self.reference_unit(); scale=max(.1,d.get("size",3)/3); anchors=[([pts[0][0]+u*14*scale,pts[0][1]+u*10*scale],0)]
        else:
            for a,b in zip(pts,pts[1:]):
                dx=b[0]-a[0]; dy=b[1]-a[1]
                if math.hypot(dx,dy)<self.reference_unit()*45:continue
                angle=-math.degrees(math.atan2(dy,dx)); angle=(angle+90)%180-90
                anchors.append(([(a[0]+b[0])/2,(a[1]+b[1])/2],angle))
        for q,angle in anchors:
            result.append(dict(kind='text',name=d['name'],coords=[q],font=font.toString(),color=d['color'],rotation=angle,boxed=k=='airway',parent_id=d['id'],**(dict(bound_id=d['id'],bound_anchor=list(pts[0])) if k=='point' else {}),stroke_alpha=d.get('stroke_alpha',100),visible=d.get('visible',True)))
        return result
    def migrate_objects(self,objects):
        out=[]
        for d in objects:
            d.setdefault('id',uuid.uuid4().hex); out.append(d)
            if d['kind'] in ('point','airway') and not d.get('labels_detached'):
                d['labels_detached']=True; out.extend(self.independent_labels(d))
        return out
    def add(self,d):
        l=self.build(d); d.setdefault("id",uuid.uuid4().hex); self.items.append((d,l)); item=QListWidgetItem(d['name']); item.setData(enum(Qt,'ItemDataRole','UserRole'),d['id']); item.setFlags(item.flags()|CHECKABLE); item.setCheckState(CHECKED if d.get('visible',True) else UNCHECKED); self.list.addItem(item); self.list.setCurrentRow(len(self.items)-1); self.refresh()
    @diag.traced
    def refresh(self,*args):
        if not self.base:return
        if self._refresh_active:self.queue_refresh(); return
        self._refresh_timer.stop(); self._refresh_active=True
        try:self._refresh_impl()
        finally:self._refresh_active=False
    @diag.traced
    def _refresh_impl(self):
        layers=[]; self._corridor_cache_next={}
        lookup={o.get("id"):o for o,l in self.items}
        for i,(d,l) in enumerate(self.items):
            if d["kind"] in ("chart_table","chart_box"):
                changed=False
                for key,ref in d.get("links",{}).items():
                    r,c=map(int,key.split(",")); o=lookup.get(ref)
                    if o and r<len(d["cells"]) and c<len(d["cells"][r]) and d["cells"][r][c]!=o["name"]:d["cells"][r][c]=o["name"]; changed=True
                if changed:l=self.build(d); self.items[i]=(d,l)
            item=self.list.item(i)
            if item is not None:d['visible']=item.checkState()==CHECKED
            if d.get('visible',True) and not d.get('folder_hidden'):
                cfg=d.get('corridor',{})
                if not cfg.get('mode') or cfg.get('center',True):layers.append(l)
                if d.get('bound_id') and d.get('leader_style','普通标注')!='普通标注':
                    leader=self.leader_layer(d,lookup)
                    if leader is not None:layers.append(leader)
                if cfg.get('mode'):
                    try:
                        key=json.dumps([d['coords'],cfg,d.get('width'),self.reference_unit(),d['name']],sort_keys=True)
                        cache=getattr(self,'_corridor_cache',{}); corridor=cache.get(key)
                        if corridor is None:corridor=self.corridor_layer(d)
                        self._corridor_cache_next[key]=corridor
                        if corridor is not None:layers.append(corridor)
                    except Exception as e:self.statusBar().showMessage('走廊生成失败：'+str(e))
        diag.note("refresh.layers", len(layers), "objects", len(self.items))
        new_layers=([self.table_preview] if getattr(self,"table_preview",None) is not None else [])+layers+[l for d,l in self.geo if d.get("visible",True)]+self.visible_base_lines()+([self.base] if self.base_visible[3] else [])
        # Keep previous layer wrappers alive until the canvas has switched layers.
        old_refs=self._render_refs
        if new_layers!=old_refs:
            self.canvas.stopRendering(); self.canvas.setLayers(new_layers)
        self._render_refs=new_layers; self._corridor_cache=self._corridor_cache_next; self._corridor_layers=layers
        self.sync_folder_tree(); self.canvas.refresh()
    def selection(self,i):
        if 0<=i<len(self.items):self.info.setText(self.items[i][0]['name']+'\n双击图层编辑坐标及样式')
        else:self.info.setText('未选择对象')
    @diag.traced
    def delete(self):
        if self.mode in ('editor','pen') and self.resume_index is not None:return
        rows=sorted({self.list.row(item) for item in self.list.selectedItems()},reverse=True)
        rows=[i for i in rows if 0<=i<len(self.items) and not self.items[i][0].get('locked',False)]
        if not rows:return
        self.checkpoint(); self.edit_index=None; self.resume_index=None; self.select_mode()
        self.list.blockSignals(True)
        try:
            for i in rows:self.items.pop(i); self.list.takeItem(i)
        finally:self.list.blockSignals(False)
        self.refresh()
    def move(self,delta):
        self.edit_index=None
        i=self.list.currentRow(); j=i+delta
        if 0<=i<len(self.items) and 0<=j<len(self.items):
            self.checkpoint(); self.list.blockSignals(True)
            try:
                self.items[i],self.items[j]=self.items[j],self.items[i]; item=self.list.takeItem(i); self.list.insertItem(j,item); self.list.setCurrentRow(j)
            finally:self.list.blockSignals(False)
            self.refresh(); self.edit_selected(); self.mode='select'
    def edit(self):
        i=self.list.currentRow()
        if i<0:return
        d=dict(self.items[i][0]); name=self.ask('属性','名称',d['name'])
        if name is None:return
        d['name']=name; d['color']=self.color(d['color'])
        if d['kind']=='text':
            f=QFont(); f.fromString(d['font']); f,ok=QFontDialog.getFont(f,self)
            if ok:d['font']=f.toString()
        else:
            w,ok=QInputDialog.getDouble(self,'属性','线宽 mm',d.get('width',.5),.05,10,2)
            if ok:d['width']=w
            if d['kind']=='point':
                s,ok=QInputDialog.getItem(self,'符号','形状',['triangle','circle','square','diamond','cross'],0,False)
                if ok:d['symbol']=s
            else:
                s,ok=QInputDialog.getItem(self,'线型','样式',['实线','虚线'],int(d.get('dash',False)),False)
                if ok:d['dash']=s=='虚线'
            if d['kind'] in ('point','polygon'):d['fill']=self.color(d.get('fill','#ffffff'))
        self.items[i]=(d,self.build(d)); self.list.item(i).setText(name); self.selection(i); self.refresh()
    @diag.traced
    def save(self):
        p,_=QFileDialog.getSaveFileName(self,'保存工程','','Sector project (*.smap)')
        if not p:return
        if not p.endswith('.smap'):p+='.smap'
        e=self.canvas.extent(); data=dict(version=3,default_scale=self.default_scale,region=self.region,project_name=self.project_name,base=self.basepath if self.basepath!=str(ROOT/'data/world.geojson') else 'builtin',land=self.land,sea=self.sea,border=self.border,coast_color=self.coast_color,show_province=self.show_province,base_visible=self.base_visible,mark_color=self.mark_color,extent=[e.xMinimum(),e.yMinimum(),e.xMaximum(),e.yMaximum()],objects=[d for d,l in self.items],geo=[d for d,l in self.geo]); self.guarded(lambda:Path(p).write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf8'))
    @diag.traced
    def load(self):
        p,_=QFileDialog.getOpenFileName(self,'打开工程','','Sector project (*.smap)')
        if not p:return
        def run():
            d=json.loads(Path(p).read_text(encoding='utf8')); base=str(ROOT/'data/world.geojson') if d['base']=='builtin' else d['base']; test=QgsVectorLayer(base,'test','ogr')
            if not test.isValid():raise ValueError('找不到工程底图')
            for obj in d['objects']:self.build(obj)
            geo=[(g,self.geo_layer(g)) for g in d.get('geo',[])]
            self.history.clear(); self.future.clear(); self.edit_index=None; self.resume_index=None; self.pending_refs={}; self.vertices.clear(); self.preview.reset(POLYGON); self.items=[]; self.list.clear(); self.basepath=base; self.land=d['land']; self.sea=d['sea']; self.border=d['border']; self.coast_color=d.get('coast_color','#879da9'); self.show_province=bool(d.get('show_province',False)); self.base_visible=d.get("base_visible",[True,True,self.show_province,True,True]); self.base_visible=(self.base_visible+[True]*6)[:6]; self.mark_color=d.get("mark_color",self.border); self.province_action.setChecked(self.show_province); self.load_base()
            self.default_scale=d.get('default_scale',1.0); self.region=d.get('region') or d['extent']
            for obj in self.migrate_objects(d['objects']):self.add(obj)
            self.geo=geo; self.geo_relist()
            self.region=d.get('region') or d['extent']; self.items=[(o,self.build(o)) for o,l in self.items]; self.project_name=d.get('project_name',Path(p).stem); self.setWindowTitle('Sector Map Studio V1.0.2 Beta — '+self.project_name); self.canvas.setExtent(QgsRectangle(*d['extent'])); self.update_region_mask(); self.refresh()
        self.guarded(run)
    @diag.traced
    def export(self):
        dlg=QDialog(self); dlg.setWindowTitle('导出地图'); form=QFormLayout(dlg)
        scope=QComboBox(); scope.addItems(['完整工作区域','当前视角']); form.addRow('范围',scope)
        fmt=QComboBox(); fmt.addItems(['PNG','JPEG','SVG','PDF']); form.addRow('格式',fmt)
        width=QSpinBox(); height=QSpinBox(); dpi=QSpinBox()
        for box in (width,height):box.setRange(100,16000)
        dpi.setRange(72,600); dpi.setValue(300); width.setValue(3840)
        def extent():return QgsRectangle(*self.region) if scope.currentIndex()==0 and self.region else QgsRectangle(self.canvas.extent())
        def ratio():
            e=extent(); return e.height()/max(e.width(),1e-12)
        height.setValue(round(width.value()*ratio())); lock=QCheckBox('保持地理范围宽高比'); lock.setChecked(True)
        form.addRow('宽度（px）',width); form.addRow('高度（px）',height); form.addRow(lock); form.addRow('DPI',dpi)
        def sync_h(*args):
            if lock.isChecked():
                height.blockSignals(True); height.setValue(round(width.value()*ratio())); height.blockSignals(False)
        def sync_w(*args):
            if lock.isChecked():
                width.blockSignals(True); width.setValue(round(height.value()/max(ratio(),1e-12))); width.blockSignals(False)
        width.valueChanged.connect(sync_h); height.valueChanged.connect(sync_w); scope.currentIndexChanged.connect(sync_h); lock.toggled.connect(sync_h)
        transparent=QCheckBox('透明背景（PNG）'); form.addRow(transparent)
        form.addRow(QLabel('自定义比例时扩展地图范围，不拉伸地理图形。'))
        buttons=QDialogButtonBox(enum(QDialogButtonBox,'StandardButton','Ok')|enum(QDialogButtonBox,'StandardButton','Cancel')); form.addRow(buttons); buttons.accepted.connect(dlg.accept); buttons.rejected.connect(dlg.reject)
        if not (getattr(dlg,'exec',None) or dlg.exec_)():return
        ext={'PNG':'png','JPEG':'jpg','SVG':'svg','PDF':'pdf'}[fmt.currentText()]; p,_=QFileDialog.getSaveFileName(self,'保存地图','',fmt.currentText()+' (*.'+ext+')')
        if not p:return
        if not p.lower().endswith('.'+ext):p+='.'+ext
        def run():
            w,h=width.value(),height.value(); resolution=dpi.value(); e=extent(); layers=self.canvas.layers()
            diag.note("export.settings", ext, w, h, resolution, len(layers))
            if w*h>100000000:raise ValueError('像素总数超过一亿，请降低尺寸')
            if ext in ('png','jpg'):
                ms=QgsMapSettings(self.canvas.mapSettings()); ms.setLayers(layers); ms.setOutputSize(QSize(w,h)); ms.setOutputDpi(resolution); ms.setExtent(e); ms.setBackgroundColor(QColor(0,0,0,0) if ext=='png' and transparent.isChecked() else QColor(self.canvas.mapSettings().backgroundColor()))
                # Export physical pixels independently of the screen's device pixel ratio.
                if hasattr(ms,'setDevicePixelRatio'):ms.setDevicePixelRatio(1.0)
                from qgis.PyQt.QtGui import QImageWriter
                from qgis.PyQt.QtCore import QSaveFile, QIODevice
                failures=[]; img=None
                # Sequential rendering avoids parallel renderer contention during export.
                for renderer in (QgsMapRendererSequentialJob,QgsMapRendererParallelJob):
                    try:
                        diag.note("export.render.begin", renderer.__name__)
                        job=renderer(ms); job.start(); job.waitForFinished(); candidate=job.renderedImage()
                        diag.note("export.render.end", renderer.__name__)
                        if candidate.isNull():raise RuntimeError('渲染返回空图像')
                        if (candidate.width(),candidate.height())!=(w,h):
                            raise RuntimeError(f'渲染尺寸异常：{candidate.width()}×{candidate.height()}，预期 {w}×{h}')
                        errors=job.errors()
                        if errors:raise RuntimeError('；'.join(str(getattr(err,'message',err)) for err in errors))
                        img=candidate; break
                    except Exception as exc:
                        diag.error("export.render.error", exc); failures.append(renderer.__name__+': '+str(exc))
                if img is None:raise RuntimeError('地图渲染失败：'+'；'.join(failures))
                img.setDevicePixelRatio(1.0)
                img.setDotsPerMeterX(round(resolution/0.0254)); img.setDotsPerMeterY(round(resolution/0.0254))
                # Atomic write: preserve an existing export if encoding or writing fails.
                target=QSaveFile(p)
                if not target.open(enum(QIODevice,'OpenModeFlag','WriteOnly')):
                    raise RuntimeError('无法打开导出文件：'+target.errorString())
                writer=QImageWriter(target,b'png' if ext=='png' else b'jpeg')
                if ext=='jpg':writer.setQuality(95)
                diag.note("export.encode.begin", ext)
                if not writer.write(img):
                    reason=writer.errorString(); target.cancelWriting(); raise RuntimeError('图片编码或写入失败：'+reason)
                diag.note("export.encode.end", ext)
                if not target.commit():raise RuntimeError('无法保存导出文件：'+target.errorString())
            else:
                mm=w/resolution*25.4; hh=h/resolution*25.4; layout=QgsPrintLayout(self.project); layout.initializeDefaults(); layout.renderContext().setDpi(resolution); layout.pageCollection().pages()[0].setPageSize(QgsLayoutSize(mm,hh)); m=QgsLayoutItemMap(layout); layout.addLayoutItem(m); m.attemptMove(QgsLayoutPoint(0,0)); m.attemptResize(QgsLayoutSize(mm,hh)); m.setCrs(self.canvas.mapSettings().destinationCrs()); m.setLayers(layers); m.setKeepLayerSet(True); m.setBackgroundColor(QColor(self.canvas.mapSettings().backgroundColor())); m.zoomToExtent(e); exporter=QgsLayoutExporter(layout)
                settings=QgsLayoutExporter.SvgExportSettings() if ext=='svg' else QgsLayoutExporter.PdfExportSettings(); settings.dpi=resolution
                result=exporter.exportToSvg(p,settings) if ext=='svg' else exporter.exportToPdf(p,settings)
                if result!=EXPORT_SUCCESS:raise RuntimeError('导出失败：'+str(result))
            if not os.path.isfile(p) or os.path.getsize(p)==0:raise RuntimeError('导出文件为空')
            QMessageBox.information(self,'导出','已保存：'+p)
        self.guarded(run)

def parse_pair(s):
    s=s.strip().upper()
    parts=re.split(r'[,，;]+',s)
    if len(parts)!=2:
        m=re.fullmatch(r'([NS].+?)\s*([EW].+)',s)
        if m:parts=list(m.groups())
        else:parts=s.split()
    if len(parts)!=2:raise ValueError('请输入 纬度,经度 或 N... E...：'+s)
    def axis(t,lat):
        t=t.strip(); hemi='NS' if lat else 'EW'; other='EW' if lat else 'NS'
        if any(c in t for c in other):raise ValueError('经纬度方向错误：'+t)
        m=re.fullmatch(r'([NSEW])(\d{6,7})(\.\d+)?',t)
        if m:
            h,d,f=m.groups(); n=len(d)-4
            if n not in ((2,3) if lat else (3,)):raise ValueError('紧凑坐标位数错误')
            t=h+d[:n]+' '+d[n:n+2]+' '+d[n+2:]+(f or '')
        elif re.fullmatch(r'[NSEW]\d{2,3}\.\d{1,2}\.\d{1,2}(?:\.\d+)?',t):
            t=t.replace('.', ' ',2)
        if not re.fullmatch(r'[NSEW+\-]?\s*\d+(?:\.\d+)?(?:[ °º:]+\d+(?:\.\d+)?(?:[ \u2032\':]+\d+(?:\.\d+)?)?)?[ °º\u2032\u2033\'"]*[NSEW]?',t):raise ValueError('坐标格式错误：'+t)
        v=coordinate(t)
        if abs(v)>(90 if lat else 180):raise ValueError('坐标超出范围')
        return v
    return [axis(parts[1],False),axis(parts[0],True)]

def launch():
    global window
    old=globals().get("window")
    if old is not None:
        try: old.close()
        except RuntimeError: pass
    window=Window(); window.show(); window.startup(); return window

if __name__=='__main__':
    app=QgsApplication([],True)
    if os.environ.get('QGIS_PREFIX_PATH'):app.setPrefixPath(os.environ['QGIS_PREFIX_PATH'],True)
    app.initQgis(); launch(); (getattr(app, 'exec', None) or app.exec_)(); window.close()
