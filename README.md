# 模块一：双专家矿山评审智能体（框架与包管理）

本仓库按《矿山矿业智能体群开发需求书（新版）》模块一建设，只交付**框架层与包管理**，复用既有 ESD 桌面 APP 的 Electron + FastAPI 架构。

> 需求书里的“七个模块、七个人”指七个独立模块，不是模块一里有七个角色。模块一明确要求“地质、采矿两个独立技能”，详见 `docs/模块划分说明.md`。

## 一、这份交付包含什么

| 层 | 内容 |
| --- | --- |
| 桌面壳 | Electron 多窗口启动器；地质、采矿各自独立窗口、独立 session partition、独立会话 |
| 后端框架 | FastAPI 服务、SSE 流式问答、配置自检、模型白名单、模型切换 |
| 双角色 | 高级地质工程师 / 高级采矿工程师两套入口、提示词、检索域、禁止输出清单、六段模板 |
| 知识库 | K0—K5 六类目录、DocMeta 十二项著录校验、切片、BM25 检索、检索层权限过滤、K6/K7 预留 |
| 公共组件 | 引用与条号校验、越界拦截、拒答与缺项三段式、日志与台账、配置导出包 |
| 规则框架 | 判据卡 YAML 加载器、7 条基础核验规则、可执行形式求值、取数器接口 |
| 包管理 | `requirements.txt` 锁定后端依赖、`package.json/package-lock.json` 锁定前端依赖、依赖安装/启动/打包脚本 |
| 文档 | 架构、接口、包管理与构建、部署与模型配置、框架边界 |

## 二、这份交付不包含什么

以下属于模块一业务交付内容，不在本仓库范围，需另行补齐并按需求书验收：

1. 45 项以上现行标准语料、版本核对截图、5% 切片抽检记录
2. 地质 20 张 + 采矿 15 张正式判据卡（本仓库只提供加载器与格式示例）
3. 45 对脱敏案例（地质 30 对、采矿 15 对）
4. 现场演示用的验收测试报告、操作手册截图
5. 甲方私有资料（K5）与任何涉密报告

`rules/cards/example.yaml.sample` 只是格式示例，不会被加载，也不得直接用于评审。

## 三、目录结构

```
ESD-Module1-Framework/
├─ electron/              Electron 主进程与 preload
├─ renderer/              启动器与智能体工作台 UI
├─ app/
│  ├─ config.py           配置加载、交付模式自检、千问白名单
│  ├─ llm.py              Ollama 提供方、探活、模型列表/切换/卸载/预热
│  ├─ agents.py           双角色运行时、会话、检索、SSE、串联
│  └─ server.py           FastAPI 接口
├─ roles/agents.py        两套角色提示词、边界、模板、交接摘要
├─ knowledge_base/kb.py   著录校验、切片、BM25、权限过滤、版本时点
├─ common_components/
│  ├─ components.py       四项公共组件
│  └─ exporter.py         配置导出包
├─ rules/
│  ├─ criteria_cards.py   判据卡 YAML 加载器
│  ├─ verifiers.py        基础核验规则与可执行形式求值
│  ├─ extractors.py       取数器
│  └─ cards/              判据卡目录（默认空）
├─ config/settings.yaml   运行配置
├─ data/kb/K0—K5/         知识库目录
├─ scripts/               依赖安装、开发、打包脚本
├─ tests/                 框架冒烟测试
└─ docs/                  架构、接口、包管理、部署文档
```

## 四、快速开始

### 1. 安装依赖

双击 `安装模块一.bat`，或手动执行：

```bat
python -m pip install --target .deps -r requirements.txt
npm install
```

`python-embed` 是可选便携运行时。没有它时使用系统 Python 3.11+；有它且带 pip 时脚本会自动优先使用。

### 2. 启动

```bat
启动模块一.bat
```

开发模式也可以执行 `scripts\dev.bat`，后端与 Electron 由主进程一起拉起。默认端口 `8720`，避免与已有 ESD MineAgent（8710）冲突。

### 3. 打包

```bat
scripts\build.bat
```

产物在 `dist\`。打包前会把 `.deps`、`python-embed` 一并放入安装包；两者都不入库。

## 五、模型要求

- 只允许千问（Qwen）系列，`config/settings.yaml` 的 `llm.allowed_model_prefixes` 与后端双重校验
- 默认 `qwen3:30b-a3b-instruct-2507-q4_K_M`，30B–50B 档位
- 启动器首页“问答模型”面板可切换本机已安装的 Qwen 模型，选择写入 `data/model-choice.json`
- 交付模式 `runtime.mode=delivery` 下，公有 API 地址会直接拒绝启动

## 六、边界与验收

本仓库的定位是“可运行的框架底座”，用于后续填充语料、判据卡和案例。需求书中的一票否决项（虚构条号、废止标准当现行、资料缺失仍下结论、多角色共用会话、主账号不在甲方控制）均已在框架层预留校验点和日志位；正式验收需在业务内容补齐后逐项演示。

## 七、仓库

私有仓库：`https://github.com/hu-hu21/esd-module1-framework`
