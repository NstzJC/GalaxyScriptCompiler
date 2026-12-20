# Build 98370 官方 Galaxy 库

本目录收录的《星际争霸Ⅱ》官方 Galaxy 库、脚本、触发器定义和本地化文本的著作权及其他权利均归暴雪娱乐（Blizzard Entertainment, Inc.）所有。项目的 Apache-2.0 许可不适用于这些资料。详见[权利声明](../../../NOTICE)和[文件来源清单](catalog.json)。

在 checker 源码目录运行以下命令。地图路径可以指向组件目录或 MPQ 归档。

```powershell
python -m galaxy_script_compiler MyMap.SC2Map --strict --show-includes
python -m galaxy_script_compiler MyScript.galaxy --document-info MyMap.SC2Map/DocumentInfo --strict --show-includes
```

地图模式从图内读取 `DocumentInfo`，按依赖选库，并尝试由 `Triggers` 生成完整地图脚本进行预检。自动模式在重建失败且包内已有 `MapScript.galaxy` 时会检查存稿，并标明回退。独立脚本通过 `--document-info` 指定依赖文件，复用配置时也可以填写 `document_info`。默认官方库为 Build 98370，可以用 `--official-libs` 切换到另一构建目录。脚本使用了地图全局变量或前序 include 时，用整图入口检查。

## 选库依据

1. 地图或模组的 `DocumentInfo` 确定直接依赖。checker 保留每条声明的原始 `bnet:` 名称、版本、编号和可选的 `file:` 路径。
2. checker 从 Core 开始，根据 `file:` 匹配本地包。21 条标准包记录来自本构建的编辑器程序，另有 256 个包的依赖记录来自各自的 `DocumentInfo`。例如 AlliedCommanders 的文档声明 StarCoop，标准表中的 StarCoop 又依赖 Void 战役。[包依赖清单](package-dependencies.json)
3. checker 按声明顺序递归处理依赖，每个包首次遇到时先加入它的父包，后加入它自己。后加入的包覆盖同名虚拟路径。地图内部文件及显式配置的本地 include 目录优先。同级包顺序采用本地预检规则，编辑器在所有依赖组合下的覆盖顺序尚未逐一对照。
4. JSON 结果中的 `dependencies.official_libraries` 列出实际包顺序、未解析的原始声明和父包未知的包。`loaded_includes` 的 `official_package` 或 `published_package` 标明命中的来源。指定版本的 `bnet:` 依赖按发布名、区服和版本单独匹配，可以使用本地登记的私有库，也可以授权下载公开库。[战网库目录](../../battlenet/README.md)

## 收录范围

| 内容 | 文件数 | 用途 |
|---|---:|---|
| Mod 和战役包的共享 Galaxy 源码 | 822 | 涵盖 269 个包中的原生声明、AI、战役、合作模式、突变因子等，可按地图依赖选用 |
| 随包关卡内的 Galaxy 源码 | 206 | 按关卡归档，保留关卡私有作用域 |
| 安装包内 Battle.net 地图归档的 Galaxy 成员 | 24 | 按原始归档名和成员路径保存在 `archives/` |
| 编辑器触发器库定义 | 25 | 24 份 `.SC2Lib` 和 1 份 `.TriggerLib`，可用于查阅和维护 |
| 包根触发器定义 | 1 | `campaigns/swarmstoryutil.sc2mod/Triggers` 提供战役库 `281DEC45` |
| 编辑器触发器库注册清单 | 17 | 各包的 `TriggerLibs/LibraryList.xml` 记录 GUI 库的注册顺序 |
| enUS 触发器名称表 | 4 | LibertyStory、VoidStory、Core 和 Swarm 包中 7 个 GUI 库的 787 个整数或位预设名称键，可为缺少显式标识符的组和成员提供原始英文名称 |

安装索引中的 20 份诺娃关卡私有脚本和 3 份英文触发器名称表尚未取得。后者属 SwarmStory、SwarmStoryUtil 和 StarCoop，这三个包的依赖和可用源码仍按清单加载。每项未取得文件的路径与内容键都保存在 `unavailable` 字段。[完整来源清单](catalog.json)

## 维护

`catalog.json` 用安装包虚拟路径标识来源，`path` 指向项目内唯一的维护位置。不同包里的同名库可以分别修改。最初的 132 份文件沿用 `TriggerLibs/` 位置，其余直接提取的文件保存在 `packages/`。添加新脚本时同时维护清单的原始包路径和本地位置。新增游戏 Build 时可建立独立的构建目录，再切换项目的 `official_libs`。

以下命令从 checker 源码目录运行，按来源清单逐项检查 SHA-256，列出本地修改或缺失的文件，覆盖 1,099 个已提取条目。

```powershell
python libraries/blizzard/verify.py libraries/blizzard/98370
```

## 标准依赖表的取证位置

本机构建的 CASC Build Key 为 `bb10ee62e9cf3678dfa74233d5657757`。编辑器文件为 `Support64/SC2Editor_x64.exe`，其 SHA-256 保存在依赖清单的 `editor_sha256` 字段。PE 文件偏移 80,148,288 对应虚拟地址 `0x144c70f40`。表中有 21 条记录，每条 40 字节，保存包路径指针和四个可空的父包路径指针。初始化代码在 `0x141d59516` 取表地址，在 `0x141d5952b` 写入记录数 21。840 字节表区的 SHA-256 为 `c80f094f6df01a024676e8f83900390074c1f952ea29ddb34d27075ed9c114ec`。
