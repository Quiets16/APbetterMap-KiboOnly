"""内置扫图路线矢量数据、状态校验与区域查询。"""
from dataclasses import dataclass
import math

from .mapdata import REGIONS, SIZE

ROUTE_AUTHOR = "故障杭州人"
ROUTE_VIDEO_TITLE = "《蓝色星原》闪光/异色奇波刷新扫图路线一图流"
ROUTE_VIDEO_URL = "https://www.bilibili.com/video/BV1Db1rzeEpw/"

# 与 render.METERS_PER_PIXEL 保持一致，避免模块循环导入。
_METERS_PER_PIXEL = {"xysg": 2100 / SIZE, "fls": 2500 / SIZE, "xll": 350 / 2048}


@dataclass(frozen=True)
class RouteSegment:
    id: str
    name: str
    color: str
    points: tuple[tuple[float, float], ...]
    badge: str = ""
    start_label: str = ""
    end_label: str = ""
    optional: bool = False


@dataclass(frozen=True)
class RoutePreset:
    id: str
    region: str
    name: str
    subtitle: str
    description: str
    segments: tuple[RouteSegment, ...]


BUILTIN_PRESETS = (
    RoutePreset(
        id='xysg_sweep',
        region='xysg',
        name='全图扫图路线',
        subtitle='奇波骑乘扫图 · 526 个窝点 · 3 条路线',
        description='沿箭头方向骑乘扫图，共 3 条路线覆盖新芽山谷全图 526 个窝点。',
        segments=(
            RouteSegment(
                id='xysg_sweep_1',
                name='01 路线 1',
                color='#FF645B',
                badge='1',
                start_label='灰石遗迹·简易节点',
                end_label='菇噜噜',
                optional=False,
                points=((2664.8, 5252.5), (2797.5, 4573.6), (2778.1, 4486.2), (2496.6, 4394.0), (2428.7, 4394.0), (2336.5, 4340.6), (2152.1, 4311.5), (1860.9, 4772.5), (1817.2, 4801.7), (1773.5, 4758.0), (1370.7, 4010.6), (1395.0, 3962.1), (1589.1, 3879.6), (1647.3, 3831.1), (1933.7, 3695.2), (2006.5, 3685.5), (2734.4, 4049.4), (2783.0, 4034.9), (2865.5, 3646.6), (2889.7, 3612.7), (3079.0, 2831.3), (3054.7, 2811.9), (2385.0, 2976.9), (2278.2, 3030.3), (2118.1, 3059.4), (1603.7, 3214.7), (1506.6, 3224.4), (1521.2, 3156.5), (2700.5, 1841.3), (2710.2, 1807.3), (2807.2, 1724.8), (2889.7, 1734.5), (2952.8, 1690.9), (2967.4, 1637.5), (2928.6, 1569.5),),
            ),
            RouteSegment(
                id='xysg_sweep_2',
                name='02 路线 2',
                color='#FFC74A',
                badge='2',
                start_label='幽湾白陵·简易节点',
                end_label='火岩卫',
                optional=False,
                points=((3855.5, 1074.5), (3413.9, 1365.7), (3428.4, 1336.6), (3709.9, 1127.9), (3855.5, 1074.5), (3904.0, 953.2), (4005.9, 861.0), (4073.9, 851.3), (4971.7, 1710.3), (4981.4, 1753.9), (4952.3, 1773.4), (4573.7, 1807.3), (4525.2, 1792.8), (3947.7, 1875.3), (3874.9, 1865.6), (3263.4, 1923.8), (3239.1, 1957.8), (3355.6, 2486.8), (3389.6, 2520.7), (4437.9, 2545.0), (4568.9, 2588.7), (5112.4, 3025.4), (5238.6, 3918.4), (5311.4, 3908.7), (5782.1, 3588.4), (5825.8, 3598.1), (6383.9, 4131.9), (6422.8, 4127.1), (6597.5, 3845.6), (6592.6, 3782.5), (5879.2, 2841.0),),
            ),
            RouteSegment(
                id='xysg_sweep_3',
                name='03 路线 3',
                color='#9A89FF',
                badge='3',
                start_label='炎晶甲',
                end_label='铁鬃霸主',
                optional=False,
                points=((6272.3, 4428.0), (6238.3, 4394.0), (5952.0, 4311.5), (5913.2, 4282.4), (5845.2, 4301.8), (5670.5, 5524.8), (5685.1, 5587.9), (5510.4, 5597.6), (5413.3, 5485.9), (5379.3, 5413.2), (5321.1, 5374.3), (5170.7, 5155.9), (5059.0, 5068.6), (4918.3, 4889.0), (4869.8, 4869.6), (4845.5, 4884.2), (5068.8, 6398.3), (5034.8, 6427.4), (3981.7, 6262.4), (3933.1, 6291.6), (3642.0, 7364.1), (3617.7, 7393.2), (3559.5, 7359.2), (2719.9, 5927.6), (2719.9, 5835.4), (4263.1, 5388.9), (4306.8, 5335.5), (4263.1, 5306.4), (3554.6, 5214.2), (3520.6, 5141.4), (3481.8, 5112.3), (3418.7, 5117.1), (3365.3, 5180.2),),
            ),
        ),
    ),
    RoutePreset(
        id='xysg_simple',
        region='xysg',
        name='极简甜品路线',
        subtitle='14 基础点 + 2 可选 Boss · 基础覆盖约 75%（含加餐 85%）',
        description='从编号传送点出发，沿箭头直线飞，飞完即走；黄色为可选 Boss 加餐路线。',
        segments=(
            RouteSegment(
                id='xysg_simple_1',
                name='01 雾叶密林',
                color='#FF645B',
                badge='1',
                start_label='雾叶密林',
                end_label='',
                optional=False,
                points=((2508.0, 4147.9), (2506.2, 3743.8), (2525.6, 3695.3), (2506.2, 3617.7), (2481.9, 3598.2), (1360.9, 3598.2), (1336.6, 3617.7), (1336.6, 3908.8), (1322.0, 3928.3), (1336.6, 4122.4),),
            ),
            RouteSegment(
                id='xysg_simple_2',
                name='02 缘岩山地',
                color='#FF645B',
                badge='2',
                start_label='缘岩山地',
                end_label='',
                optional=False,
                points=((5783.3, 4342.8), (6010.1, 4738.7), (6048.9, 4772.7), (6097.4, 4743.6), (6136.3, 4646.5), (6233.3, 4530.0), (6267.3, 4418.4),),
            ),
            RouteSegment(
                id='xysg_simple_3',
                name='03 倚风林地',
                color='#FF645B',
                badge='3',
                start_label='倚风林地',
                end_label='',
                optional=False,
                points=((5203.0, 5283.2), (5214.2, 5825.8), (5748.0, 5811.2), (5748.0, 5301.7),),
            ),
            RouteSegment(
                id='xysg_simple_4',
                name='04 沐风小径',
                color='#FF645B',
                badge='4',
                start_label='沐风小径',
                end_label='',
                optional=False,
                points=((4453.9, 5230.5), (4088.3, 5437.6), (4044.6, 5481.2), (3981.5, 5490.9), (3913.6, 5423.0), (3869.9, 5287.1), (3719.4, 5049.3),),
            ),
            RouteSegment(
                id='xysg_simple_5',
                name='05 迹影崖谷',
                color='#FF645B',
                badge='5',
                start_label='迹影崖谷',
                end_label='',
                optional=False,
                points=((3782.0, 2144.4), (3326.4, 2409.3), (3345.8, 2496.6), (3442.8, 2637.3), (3476.8, 2734.4), (3505.9, 2753.8), (3564.2, 2860.6), (3593.3, 2875.1), (4034.9, 2627.6),),
            ),
            RouteSegment(
                id='xysg_simple_6',
                name='06 狼嚎平原',
                color='#FF645B',
                badge='6',
                start_label='狼嚎平原',
                end_label='',
                optional=False,
                points=((3166.2, 6277.1), (2753.7, 6034.5), (2729.4, 6000.5), (2758.5, 5961.7), (3074.0, 5782.1),),
            ),
            RouteSegment(
                id='xysg_simple_7',
                name='07 灰石遗迹',
                color='#FF645B',
                badge='7',
                start_label='灰石遗迹',
                end_label='',
                optional=False,
                points=((2665.9, 5254.7), (3088.6, 5500.6), (3137.1, 5510.3), (3311.8, 5219.2), (3340.9, 5199.8),),
            ),
            RouteSegment(
                id='xysg_simple_8',
                name='08 帝那图姆',
                color='#FF645B',
                badge='8',
                start_label='帝那图姆',
                end_label='',
                optional=False,
                points=((2454.5, 2439.3), (2452.8, 2744.1), (2467.4, 2773.2), (2452.8, 2967.4), (2981.8, 2981.9),),
            ),
            RouteSegment(
                id='xysg_simple_9',
                name='09 残迹深渊',
                color='#FF645B',
                badge='9',
                start_label='残迹深渊',
                end_label='',
                optional=False,
                points=((3978.4, 6229.5), (3961.5, 5520.7), (4461.4, 5939.2),),
            ),
            RouteSegment(
                id='xysg_simple_10',
                name='10 风障山坞',
                color='#FF645B',
                badge='10',
                start_label='风障山坞',
                end_label='',
                optional=False,
                points=((5796.6, 3627.4), (5898.5, 3554.6), (5898.5, 3515.7), (5641.3, 3088.7), (5189.9, 3336.2),),
            ),
            RouteSegment(
                id='xysg_simple_11',
                name='11 幽湾白陵',
                color='#FF645B',
                badge='11',
                start_label='幽湾白陵',
                end_label='',
                optional=False,
                points=((3866.8, 1065.1), (4306.7, 1065.0),),
            ),
            RouteSegment(
                id='xysg_simple_12',
                name='12 传送点',
                color='#FF645B',
                badge='12',
                start_label='传送点',
                end_label='',
                optional=False,
                points=((5183.0, 6593.5), (4932.7, 6141.2), (4971.5, 6117.0), (5432.6, 6117.0),),
            ),
            RouteSegment(
                id='xysg_simple_13',
                name='13 唤雷遗迹',
                color='#FF645B',
                badge='13',
                start_label='唤雷遗迹',
                end_label='',
                optional=False,
                points=((4532.6, 1916.0), (4529.9, 2676.2),),
            ),
            RouteSegment(
                id='xysg_simple_14',
                name='14 夏露露村',
                color='#FF645B',
                badge='14',
                start_label='夏露露村',
                end_label='',
                optional=False,
                points=((3559.1, 7966.5), (3559.3, 7519.5),),
            ),
            RouteSegment(
                id='xysg_simple_boss_1',
                name='加餐·菇噜噜',
                color='#FFC74A',
                badge='+',
                start_label='帝那图姆',
                end_label='菇噜噜',
                optional=True,
                points=((2452.8, 2438.4), (2787.7, 1792.9), (2884.7, 1647.3), (3583.6, 1661.9), (3646.7, 1642.5), (3675.8, 1661.9), (4034.9, 2302.5),),
            ),
            RouteSegment(
                id='xysg_simple_boss_2',
                name='加餐·黄羽阿尔比',
                color='#FFC74A',
                badge='+',
                start_label='灰石遗迹',
                end_label='黄羽阿尔比',
                optional=True,
                points=((2666.3, 5253.1), (1603.5, 4981.4), (1569.6, 4952.2), (1938.4, 4292.2), (2113.1, 4292.2), (2142.2, 4272.8), (2205.3, 4292.2), (2695.5, 4292.2),),
            ),
        ),
    ),
    RoutePreset(
        id='xysg_butterfly',
        region='xysg',
        name='幻蝶×影蝠定向',
        subtitle='定向异色 · 28/28 目标窝点 · 约 1.36 km（顺路 102 窝点）',
        description='迹影崖谷出发，沿 4 段直线飞过森彩灵蝶与怯影之翼，覆盖全部幻蝶与影蝠窝点。',
        segments=(
            RouteSegment(
                id='xysg_butterfly_1',
                name='迹影崖谷 → 影蝠群',
                color='#FF645B',
                badge='1',
                start_label='迹影崖谷',
                end_label='怯影之翼 / 影蝠群',
                optional=False,
                points=((3782.7, 2143.7), (1909.4, 4622.6), (1895.8, 4606.8), (1713.5, 3816.7), (1301.5, 3931.5), (1200.2, 3060.3),),
            ),
        ),
    ),
    RoutePreset(
        id='fls_sweep',
        region='fls',
        name='全图扫图路线',
        subtitle='奇波骑乘扫图 · 621 个窝点 · 3 条路线',
        description='沿箭头方向骑乘扫图，共 3 条路线覆盖弗利斯城邦全图 621 个窝点。',
        segments=(
            RouteSegment(
                id='fls_sweep_1',
                name='01 路线 1',
                color='#FF645B',
                badge='1',
                start_label='蓝晶刺',
                end_label='幻域兽·柯瑞夏',
                optional=False,
                points=((3816.5, 6536.8), (4427.9, 6495.5), (3311.1, 6442.8), (3680.0, 5561.9), (4229.0, 5757.9), (4292.0, 5748.2), (4549.3, 5830.7), (4592.9, 5811.3), (4588.1, 5660.8), (4520.1, 5476.4), (4515.3, 5369.6), (4262.9, 4166.1), (4049.4, 4214.6), (3777.6, 4350.5), (3758.2, 4389.3), (3753.4, 4806.7), (3733.9, 4869.8), (3675.7, 4845.5), (3331.1, 4467.0), (3277.8, 4471.8), (3224.4, 4573.7), (3180.7, 4607.7), (3190.4, 4685.4), (3243.8, 4743.6), (3282.6, 4724.2), (3258.3, 4884.3), (3258.3, 5457.0), (3234.1, 5558.9), (3171.0, 5534.6), (2870.1, 5175.5), (2792.5, 5131.8), (2773.0, 5156.1), (2676.0, 5728.8), (2627.5, 5738.5), (2190.7, 5539.5), (2093.6, 5520.1), (1588.9, 6524.7), (1195.8, 6641.1), (1026.0, 6723.6), (768.8, 6772.2), (788.2, 6684.8), (928.9, 6495.5), (938.6, 6451.9), (1846.1, 5039.6), (1836.4, 5005.7), (1545.2, 4981.4), (1462.7, 5000.8), (1423.9, 4976.5), (1224.9, 4971.7), (1176.4, 4937.7), (1035.7, 4598.0), (1006.5, 4321.4), (1205.5, 4190.4), (1297.7, 4170.9), (2045.1, 4331.1), (2098.5, 4326.2), (2142.2, 4365.1), (2321.7, 4840.7), (2350.8, 4850.4), (3054.5, 4573.7),),
            ),
            RouteSegment(
                id='fls_sweep_2',
                name='02 路线 2',
                color='#FFC74A',
                badge='2',
                start_label='环影猴',
                end_label='融冬飞瀑·简易节点',
                optional=False,
                points=((955.2, 4491.9), (972.6, 3578.9), (1040.5, 3578.9), (1875.2, 3860.3), (2030.5, 3894.3), (2054.8, 3884.6), (2040.2, 3477.0), (2064.5, 3457.5), (2530.4, 3554.6), (2559.5, 3530.3), (2554.7, 3370.2), (2535.2, 3350.8), (2515.8, 2627.7), (2481.9, 2603.4), (2433.3, 2613.1), (2316.9, 2700.5), (2224.7, 2729.6), (1938.3, 2884.9), (1860.7, 2884.9), (1826.7, 2588.9), (1807.3, 2564.6), (1749.1, 2011.3), (1783.0, 1933.7), (2457.6, 1817.2), (2486.7, 1826.9), (2913.8, 2603.4), (3010.8, 2613.1), (3336.0, 2574.3), (3408.8, 2603.4), (3549.5, 3904.0), (3578.6, 3996.2), (3622.3, 3996.2), (3879.5, 3865.2), (3918.4, 3821.5), (4277.5, 3064.5), (4282.3, 2962.5), (4229.0, 2860.6), (4195.0, 2836.4), (4180.4, 2768.4), (3782.5, 2025.9), (3724.2, 2016.2), (3544.7, 2161.8), (3481.6, 2161.8), (2972.0, 1526.0), (2981.7, 1467.8), (3311.7, 1336.8), (3418.5, 1385.3), (3471.9, 1370.7), (3515.6, 1307.7), (3505.9, 1259.1),),
            ),
            RouteSegment(
                id='fls_sweep_3',
                name='03 路线 3',
                color='#9A89FF',
                badge='3',
                start_label='执言者祭坛·简易节点',
                end_label='幻域兽·阿玛尔蒂亚',
                optional=False,
                points=((4347.1, 2485.3), (4559.0, 2860.6), (4612.3, 2909.2), (4641.5, 2909.2), (5252.9, 2486.9), (5262.6, 2448.1), (5238.4, 2423.9), (5126.8, 2404.4), (5087.9, 2375.3), (4665.7, 2273.4), (4418.2, 2181.2), (3918.4, 1477.5), (3928.1, 1443.5), (5121.9, 1264.0), (5146.2, 1288.2), (5034.6, 1763.8), (5049.1, 1846.3), (5078.2, 1880.3), (5582.9, 2098.7), (5956.6, 1987.1), (5990.6, 1928.8), (6116.8, 924.3), (6155.6, 895.2), (6825.3, 909.7), (6864.1, 938.8), (6941.8, 1254.3), (6927.2, 1293.1), (6636.1, 1385.3), (6616.6, 1458.1), (6568.1, 1506.6), (6500.2, 1506.6), (6446.8, 1453.3),),
            ),
        ),
    ),
    RoutePreset(
        id='fls_simple',
        region='fls',
        name='极简甜品路线',
        subtitle='15 基础点 + 2 可选 Boss · 基础覆盖约 63%（含加餐 73%）',
        description='从编号传送点出发，沿箭头直线飞，飞完即走；黄色为可选 Boss 加餐路线。',
        segments=(
            RouteSegment(
                id='fls_simple_1',
                name='01 执言者祭坛',
                color='#FF645B',
                badge='1',
                start_label='执言者祭坛',
                end_label='',
                optional=False,
                points=((4347.0, 2484.4), (4573.7, 2865.4), (4908.5, 2685.9), (4971.6, 2671.3), (4995.9, 2632.5), (5408.4, 2389.8), (5209.4, 2011.3),),
            ),
            RouteSegment(
                id='fls_simple_2',
                name='02 贡多洛镇',
                color='#FF645B',
                badge='2',
                start_label='贡多洛镇',
                end_label='',
                optional=False,
                points=((4256.1, 4179.3), (3544.8, 4180.6), (3549.7, 4564.0), (3515.7, 4612.5), (3540.0, 4651.3), (4224.3, 4636.7),),
            ),
            RouteSegment(
                id='fls_simple_3',
                name='03 迷迹森林',
                color='#FF645B',
                badge='3',
                start_label='迷迹森林',
                end_label='',
                optional=False,
                points=((2452.9, 5034.7), (3069.3, 5379.2), (3093.5, 5359.8), (3122.6, 5282.2), (3185.7, 5209.4), (3287.6, 4995.9), (2744.1, 4670.7), (2676.2, 4651.3),),
            ),
            RouteSegment(
                id='fls_simple_4',
                name='04 传送点',
                color='#FF645B',
                badge='4',
                start_label='传送点',
                end_label='',
                optional=False,
                points=((1416.2, 4976.9), (1414.4, 4554.2), (1467.8, 4549.4), (1778.4, 4724.1), (1802.6, 4758.1),),
            ),
            RouteSegment(
                id='fls_simple_5',
                name='05 花林幽境',
                color='#FF645B',
                badge='5',
                start_label='花林幽境',
                end_label='',
                optional=False,
                points=((1656.6, 5771.5), (1171.8, 6611.9), (206.0, 6621.6),),
            ),
            RouteSegment(
                id='fls_simple_6',
                name='06 终战之痕',
                color='#FF645B',
                badge='6',
                start_label='终战之痕',
                end_label='',
                optional=False,
                points=((4255.9, 5765.0), (4466.9, 5384.1), (4442.6, 5340.4), (3899.1, 5029.8), (3840.9, 5039.5), (3646.8, 5369.5),),
            ),
            RouteSegment(
                id='fls_simple_7',
                name='07 护林员之家',
                color='#FF645B',
                badge='7',
                start_label='护林员之家',
                end_label='',
                optional=False,
                points=((2196.0, 2042.6), (2389.8, 2380.1), (2428.7, 2399.5), (2467.5, 2365.6), (2642.2, 2059.8),),
            ),
            RouteSegment(
                id='fls_simple_8',
                name='08 缤纷巡游团',
                color='#FF645B',
                badge='8',
                start_label='缤纷巡游团',
                end_label='',
                optional=False,
                points=((2019.0, 3996.3), (1841.5, 4297.0), (1817.2, 4384.4), (2224.8, 4394.1),),
            ),
            RouteSegment(
                id='fls_simple_9',
                name='09 融冬湖',
                color='#FF645B',
                badge='9',
                start_label='融冬湖',
                end_label='',
                optional=False,
                points=((3543.3, 2061.0), (3768.1, 1928.8),),
            ),
            RouteSegment(
                id='fls_simple_10',
                name='10 弗利斯城',
                color='#FF645B',
                badge='10',
                start_label='弗利斯城',
                end_label='',
                optional=False,
                points=((2919.3, 3401.8), (2496.6, 3399.3), (2496.6, 3336.2), (2574.3, 3166.3),),
            ),
            RouteSegment(
                id='fls_simple_11',
                name='11 丰饶谷地',
                color='#FF645B',
                badge='11',
                start_label='丰饶谷地',
                end_label='',
                optional=False,
                points=((1692.8, 2533.7), (2239.4, 2850.9),),
            ),
            RouteSegment(
                id='fls_simple_12',
                name='12 瀑布湖',
                color='#FF645B',
                badge='12',
                start_label='瀑布湖',
                end_label='',
                optional=False,
                points=((3729.3, 6330.4), (3409.0, 5777.2), (3365.3, 5733.5), (2996.5, 5937.3),),
            ),
            RouteSegment(
                id='fls_simple_13',
                name='13 融冬飞瀑',
                color='#FF645B',
                badge='13',
                start_label='融冬飞瀑',
                end_label='',
                optional=False,
                points=((3426.9, 1295.1), (3054.7, 1293.1),),
            ),
            RouteSegment(
                id='fls_simple_14',
                name='14 新芽山谷',
                color='#FF645B',
                badge='14',
                start_label='新芽山谷',
                end_label='',
                optional=False,
                points=((1191.2, 2598.5), (1472.6, 2763.5),),
            ),
            RouteSegment(
                id='fls_simple_15',
                name='15 王阳关',
                color='#FF645B',
                badge='15',
                start_label='王阳关',
                end_label='',
                optional=False,
                points=((5134.4, 6443.0), (4762.9, 6442.0),),
            ),
            RouteSegment(
                id='fls_simple_boss_1',
                name='加餐·羊面悍狼',
                color='#FFC74A',
                badge='+',
                start_label='执言者祭坛',
                end_label='羊面悍狼',
                optional=True,
                points=((4345.6, 2482.0), (4311.6, 2889.7), (4321.3, 3001.3), (4301.9, 3030.4), (4316.5, 3117.8), (4287.3, 3210.0), (4234.0, 3229.4), (3637.0, 3214.8), (3632.2, 2588.8),),
            ),
            RouteSegment(
                id='fls_simple_boss_2',
                name='加餐·蓝羽西格尼',
                color='#FFC74A',
                badge='+',
                start_label='迷迹森林',
                end_label='蓝羽西格尼',
                optional=True,
                points=((2452.9, 5034.7), (2205.4, 5049.2), (2186.0, 5680.1), (2205.4, 5704.4), (2836.3, 5704.4),),
            ),
        ),
    ),
)

PRESETS_BY_ID = {preset.id: preset for preset in BUILTIN_PRESETS}
PRESETS_BY_REGION = {
    region: tuple(preset for preset in BUILTIN_PRESETS if preset.region == region)
    for region in REGIONS
}
SEGMENTS_BY_ID = {
    segment.id: segment
    for preset in BUILTIN_PRESETS
    for segment in preset.segments
}


def route_defaults():
    return {"visible": True, "show_optional": True, "selected": {}, "hidden": []}


def clean_route_state(raw):
    """整理并校验路线设置字典，过滤无效区域、预设或分段 ID。"""
    state = route_defaults()
    if not isinstance(raw, dict):
        return state
    for key in ("visible", "show_optional"):
        if isinstance(raw.get(key), bool):
            state[key] = raw[key]
    selected = raw.get("selected")
    if isinstance(selected, dict):
        cleaned_sel = {}
        for region, preset_id in selected.items():
            if not isinstance(region, str) or region not in REGIONS:
                continue
            if not isinstance(preset_id, str):
                continue
            if preset_id == "":
                cleaned_sel[region] = ""
            else:
                preset = PRESETS_BY_ID.get(preset_id)
                if preset is not None and preset.region == region:
                    cleaned_sel[region] = preset_id
        state["selected"] = cleaned_sel
    hidden = raw.get("hidden")
    if isinstance(hidden, list):
        kept = []
        seen = set()
        for seg_id in hidden:
            if isinstance(seg_id, str) and seg_id in SEGMENTS_BY_ID and seg_id not in seen:
                kept.append(seg_id)
                seen.add(seg_id)
                if len(kept) >= 200:
                    break
        state["hidden"] = kept
    return state


def presets_for_region(region):
    return PRESETS_BY_REGION.get(region, ())


def get_preset(preset_id):
    return PRESETS_BY_ID.get(preset_id)


def active_preset(region, route_state):
    if not isinstance(route_state, dict):
        return None
    selected = route_state.get("selected")
    if not isinstance(selected, dict):
        return None
    preset_id = selected.get(region, "")
    preset = PRESETS_BY_ID.get(preset_id)
    if preset is None or preset.region != region:
        return None
    return preset


def active_segments(region, route_state):
    """返回当前区域在当前开关与隐藏筛选下应绘制的路线分段。"""
    if not isinstance(route_state, dict) or not route_state.get("visible", True):
        return ()
    preset = active_preset(region, route_state)
    if preset is None:
        return ()
    show_optional = bool(route_state.get("show_optional", True))
    hidden = set(route_state.get("hidden") or ())
    return tuple(
        seg for seg in preset.segments
        if (show_optional or not seg.optional) and seg.id not in hidden
    )


def route_length_meters(segment, region):
    """计算单条路线分段在指定区域地图上的折线长度（米）。"""
    pts = segment.points
    if len(pts) < 2:
        return 0.0
    px_len = sum(math.hypot(pts[i + 1][0] - pts[i][0], pts[i + 1][1] - pts[i][1])
                 for i in range(len(pts) - 1))
    return px_len * _METERS_PER_PIXEL.get(region, 1.0)


def segment_bounds(segment):
    xs = [pt[0] for pt in segment.points]
    ys = [pt[1] for pt in segment.points]
    return min(xs), min(ys), max(xs), max(ys)


def preset_bounds(segments):
    if not segments:
        return None
    bounds = [segment_bounds(seg) for seg in segments if seg.points]
    if not bounds:
        return None
    return (
        min(b[0] for b in bounds),
        min(b[1] for b in bounds),
        max(b[2] for b in bounds),
        max(b[3] for b in bounds),
    )


def serialize_active_routes(region, route_state):
    """序列化当前区域的激活路线数据，供手机局域网同步使用。"""
    state = route_state if isinstance(route_state, dict) else route_defaults()
    preset = active_preset(region, state)
    return {
        "visible": bool(state.get("visible", True)),
        "preset_id": preset.id if preset else "",
        "preset_name": preset.name if preset else "",
        "segments": [
            {
                "id": seg.id,
                "name": seg.name,
                "color": seg.color,
                "badge": seg.badge,
                "optional": seg.optional,
                "points": [[pt[0], pt[1]] for pt in seg.points],
            }
            for seg in active_segments(region, state)
        ],
    }
