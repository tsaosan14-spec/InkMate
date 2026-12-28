# 第三方开源组件与合规归属声明（THIRD_PARTY_LICENSES）

本文档说明 **墨伴 InkMate（V0.1）** 在算法设计、参考架构及运行依赖方面的开源许可与版权合规情况。

---

## 1. PenMentor（MIT License）合规移植与归属说明

本项目核心排版避让与手绘矢量笔迹模块以 **MIT 协议兼容方式** 合法移植并对齐开源项目 **PenMentor** 的设计架构：

- **排版与留白避让模块**（对应上游 `page.py`）：
  - 本项目路径：`backend/app/core/layout/placement.py`
  - 功能范围：局部字迹锚点吸附、基于墨迹密度积分图的空白区域评分避让与防重叠落点规划。
- **手绘矢量笔迹渲染模块**（对应上游 `draw.py`）：
  - 本项目路径：`backend/app/core/ink/strokes.py`
  - 功能范围：确定性手绘抖动生成（圈选、下划线、波浪线、对勾、括号）及平滑弯曲引导箭头路径生成。

> **V0.1 阶段特别标注**：当前 V0.1 版本的上述模块为与 PenMentor 结构对齐的初版实现。待后续将上游 PenMentor 原始源码与完整 `LICENSE` 文件放入仓库并完成参数级精准对齐后，将在本节补充完整的上游版权人信息、仓库地址、提交版本号以及 MIT License 原文归属。

---

## 2. OCR_Grading_Agent 零代码复制合规声明

本项目在系统设计阶段参考了 **OCR_Grading_Agent** 的高层业务流程思路（即“上传作业/笔记图像 → 图像预处理与区域解析 → 批注内容生成 → 叠加可视化展示”的解耦管道设计）。

在此明确声明：
- 本项目对 `OCR_Grading_Agent` **仅作流程思路参考，严格坚持零代码复制**；
- 仓库中未复制、未改写、未包含 `OCR_Grading_Agent` 的任何源代码、模型权重、Prompt 文本或静态资源文件。

---

## 3. 第三方运行依赖列表

墨伴 InkMate 后端依赖以下主流开源 Python 包（版本约束见 `backend/requirements.txt`），前端使用纯原生 HTML / CSS / ES Module，无任何外部 CDN、字体或前端框架依赖：

| 依赖名称 | 用途 | 常见开源许可证 |
| :--- | :--- | :--- |
| FastAPI | 后端 Web API 框架与静态页面托管 | MIT License |
| Uvicorn | ASGI 本地开发与运行服务器 | BSD-3-Clause License |
| Pillow | 笔记图片读取、EXIF 方向校正与灰度缩放 | HPND / MIT-CMU License |
| NumPy | 墨迹密度网格计算与二维积分图加速 | BSD-3-Clause License |
| python-multipart | 解析图片上传表单（`multipart/form-data`） | Apache-2.0 License |
