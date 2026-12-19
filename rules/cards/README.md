# 判据卡目录

框架启动时会读取本目录下的 `*.yaml` / `*.yml`。没有卡时系统照常运行，只是输出中没有判据卡核验结果。

## 文件格式

```yaml
cards:
  - card_id: G01
    role: geology              # geology / mining
    review_item: 块段吨位闭合
    judge_question: 块段吨位之和与全矿资源量是否闭合？
    pass_criteria: 允许偏差不超过 ±0.5%
    basis_clause: GB/T 17766-2020 第5.2条   # 未核到条文时写“待补”
    evidence_needed: 资源量估算表、块段汇总表
    fail_judgment: 偏差超过 0.5% 或未给出闭合计算
    common_inflation: 只给全矿总量，不给块段汇总
    executable:
      字段名: tonnage_closure_dev
      比较符: "<="
      阈值: 0.005
      取数位置: 资源量估算章节 块段汇总表
    basis_nature: 规范值       # 规范值 / 经验值
```

## 规则

1. 八项字段 + `executable` 缺一不可，缺字段会直接报错，不会静默跳过。
2. `card_id` 全库唯一。
3. `basis_nature` 只能是 `规范值` 或 `经验值`；没有规范明文阈值的必须写 `经验值`。
4. `basis_clause` 必须能在知识库中核到；核不到写 `待补`，不得编造条号。
5. `example.yaml.sample` 只是格式示例，不会被加载。复制为 `*.yaml` 后按项目书补齐 20 张地质卡、15 张采矿卡。

本仓库不附带正式判据卡，正式卡属于模块一业务交付内容，另行验收。
