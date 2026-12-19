# -*- coding: utf-8 -*-
"""入库脚本：扫描 data/kb 下的 *.meta.json + 同名 .txt，逐份校验后入库并落盘"""
import glob
import json
import os
import sys

BASE = os.path.dirname(os.path.abspath(__file__))
DEPS = os.path.join(BASE, ".deps")
for p in (DEPS, BASE):
    if p not in sys.path:
        sys.path.insert(0, p)

import yaml

from knowledge_base.kb import KnowledgeBase, DocMeta, MetadataError


def main():
    cfg = yaml.safe_load(open(os.path.join(BASE, "config", "settings.yaml"), encoding="utf-8"))
    kb = KnowledgeBase(os.path.join(BASE, cfg["knowledge_base"]["cache"]))
    ok, rejected = 0, []
    total_slices = 0
    for meta_path in sorted(glob.glob(os.path.join(BASE, "data", "kb", "*.meta.json"))):
        txt_path = meta_path.replace(".meta.json", ".txt")
        name = os.path.basename(meta_path)
        if not os.path.exists(txt_path):
            rejected.append((name, "缺同名正文文件"))
            continue
        meta = json.load(open(meta_path, encoding="utf-8"))
        meta["content"] = open(txt_path, encoding="utf-8").read()
        try:
            doc = DocMeta(**{k: v for k, v in meta.items() if k in DocMeta.__dataclass_fields__})
            n = kb.add_document(doc, cfg["knowledge_base"]["slice"])
        except MetadataError as e:
            rejected.append((name, str(e)))
            continue
        ok += 1
        total_slices += n
        print("[入库] %-8s %-24s %-3s slices=%d" % (
            doc.file_no, doc.standard_name[:24], doc.domain, n))

    kb.save()
    kb.save_docs()
    print("\n合计：文档 %d 份，切片 %d 条，拒收 %d 份" % (ok, total_slices, len(rejected)))
    for n, r in rejected:
        print("  [拒收]", n, "->", r)
    print("\n统计：", json.dumps(kb.stats(), ensure_ascii=False))


if __name__ == "__main__":
    main()
