# 蓝原更好的地图 · 一网打尽（APbetterMap-KiboOnly）

《蓝色星原：旅谣》Windows 奇波扫图外置地图工具，基于 [KaCarl19/APbetterMap](https://github.com/KaCarl19/APbetterMap) 精简改版。如需宝箱、采集物、自定义标记等完整地图功能，请前往原仓库。

## 目录

- [功能](#功能)
- [下载与启动](#下载与启动)
- [反馈与建议](#反馈与建议)
- [参考与致谢](#参考与致谢)
- [免责声明](#免责声明)

## 功能

- 实时定位与云玩选窗：自动识别新芽山谷、弗利斯城邦、夏露露村及国服/海外服并显示朝向与轨迹；支持在「设置 → 目标窗口」手动绑定窗口（适配网页云玩与串流）
- 特殊奇波小地图标点：自动持续监测小地图特殊奇波图标（支持多只），边缘按方向推算约 100m 坐标、入圈自动精校，主窗/小窗/手机三端常驻显示（展开态右键单删，每日 04:00 重置）
- 扫图覆盖：仅保留奇波、地区首领、奇波蛋与传送点；骑乘 100m / 步行 35m 覆盖标记，15 秒自动扫描（切人或上下坐骑重置冷却），每日 04:00 重置，侧栏按距离列出未覆盖目标
- 内置路线：内置新芽山谷与弗利斯城邦多套矢量扫图路线，支持分段显隐、点击跳转起点并同步至悬浮窗与手机端
- 自动切人与冲刺（默认关闭）：游戏前台且骑乘时定时循环按 `1/2/3` 及冲刺就绪自动按 `Shift`，支持自定义热键与一键管理员重启
- 特殊奇波结算记录：自动识别异色 / 星彩 / 闪光结算界面并截图保存至 `data/catches/`（依赖 Windows 简体中文 OCR），支持图库预览与定位地图
- 悬浮小窗与手机同步：`Ctrl+M` 切换置顶穿透小窗（默认对截屏隐身）；支持同 Wi-Fi 手机扫码查看进度与远程控制扫图
- 其他：顶栏内置大世界刷新机制图解，支持深浅主题切换

## 下载与启动

下载：

- GitHub Releases：[APbetterMap-KiboOnly-v1.1-win64.zip](https://github.com/Quiets16/APbetterMap-KiboOnly/releases/download/v1.1/APbetterMap-KiboOnly-v1.1-win64.zip)（[全部版本](https://github.com/Quiets16/APbetterMap-KiboOnly/tags) / [更新日志](CHANGELOG.md)）
- 中国移动云盘：[点击下载](https://yun.139.com/shareweb/#/w/i/2yA8Rx5NKLHxm)

启动：

1. 解压到可写目录（避开 `C:\Program Files`），双击 `APbetterMap-KiboOnly.exe`。
2. 本地游戏需设为窗口模式或无边框全屏并保持左上角小地图可见；云玩/串流可在「设置 → 目标窗口」手动绑定窗口（网页建议 F11 全屏）。
3. 使用自动切人/冲刺且游戏以管理员权限运行时，需在侧栏点击「一键重启」或右键以管理员身份启动。
4. 更新时关闭旧版并覆盖解压原目录即可保留 `data/` 与 `config.json`。

## 反馈与建议

使用中遇到问题或有改进建议，欢迎前往 [Issues](https://github.com/Quiets16/APbetterMap-KiboOnly/issues) 提问或提交反馈。

## 参考与致谢

- 上游项目：[KaCarl19/APbetterMap](https://github.com/KaCarl19/APbetterMap)
- 扫图路线来源：B站攻略作者 故障杭州人 [《蓝色星原》闪光/异色奇波刷新扫图路线一图流](https://www.bilibili.com/video/BV1Db1rzeEpw/)（纯矢量绘制，不附带原图）
- 刷新机制图解：[@坐看云起i](https://space.bilibili.com/108344724)（V2.0，原图注明欢迎自由转载使用）
- 地图底图与点位素材：B站 Wiki「蓝色星原：旅谣 WIKI」（`wiki.biligame.com/ap`）、星原档案室互动地图（`promilia.wiki`）
- 特别鸣谢：星原档案室（蓝色星原 Wiki）、御坂1379号（Wiki 作者）

## 免责声明

- 本项目为玩家个人制作的非官方工具，与《蓝色星原：旅谣》开发商（积咪网络）、发行商（蛮啾网络）及上述第三方站点均无关联，未获得授权。
- 定位、骑乘状态、小地图标点与特殊奇波识别均通过只读截屏实现，不注入游戏进程、不读写内存、不修改游戏文件。
- 「自动切人 / 自动冲刺」默认关闭，开启后通过 Windows `SendInput` 发送按键；使用本工具产生的一切后果由使用者自行承担。
- 社区点位数据不保证完全准确或与当前版本一致；本工具及随发布包附带的第三方地图素材仅供个人学习交流与非商业使用，禁止商用或二次分发。
- 如相关权利人认为存在不妥之处，请通过 [Issues](https://github.com/Quiets16/APbetterMap-KiboOnly/issues) 联系，将及时处理或删除。
