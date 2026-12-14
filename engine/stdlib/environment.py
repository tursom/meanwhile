from .declarations import StandardModule


def build(m):
    """局部天气挂场景，区域共同状况可挂 world。这里只描述环境，不改变地图通行或传播。"""
    # origin 是来风方向。例如 {origin: N, speed: "3.5"} 表示从北方吹来，单位米/秒。
    direction = m.define('CompassPoint', 'core.Enum', values=['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW'])
    speed = m.define('WindSpeed', 'core.Decimal', min=0, places=1)
    distance = m.define('VisibilityMetres', 'core.Integer', min=0, operations=['set'])
    surface = m.define('SurfaceState', 'core.Enum', values=['dry', 'damp', 'wet', 'muddy', 'icy', 'snowy'])
    m.component('Wind',
                origin=m.property('origin', direction, '来风方向', audience='observable', importance='low'),
                speed=m.property('speed', speed, '风速', audience='observable', unit='m/s'))
    # 能见度按米记录，不是 spatial.Reach 的路径代价；设置后不会获得跨房间视野。
    m.component('Visibility',
                distance=m.property('distance', distance, '能见度', audience='observable', unit='m'))
    m.component('Ground',
                surface=m.property('surface', surface, '地表状态', audience='observable'))


MODULE = StandardModule(build=build)
