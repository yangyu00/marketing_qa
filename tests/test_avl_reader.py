"""AVL 定长字段 TSV 读取器：字段内换行、分块、尾部残缺与真实样例。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from marketing_qa.contract.avl_reader import read_fixed_field_tsv
from marketing_qa.contract.qa_io import INPUT_COLUMN_COUNT

ROOT = Path(__file__).resolve().parent.parent
SAMPLE = ROOT / "io_samples" / "marketing" / "F0924320261224000000.AVL"


class AvlReaderTest(unittest.TestCase):
    def _rows(self, text, num_fields=4, chunksize=100):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.AVL"
            path.write_text(text, encoding="utf-8")
            return [r for chunk in read_fixed_field_tsv(path, num_fields, chunksize=chunksize)
                    for r in chunk]

    def test_multiline_field_is_merged(self):
        # 4 列契约：第 3 个字段内有换行，物理行 2 条、逻辑记录 1 条
        text = "a\tb\t第一行\n第二行\td\ne\tf\tg\th\n"
        rows = self._rows(text)
        self.assertEqual(rows, [["a", "b", "第一行\n第二行", "d"],
                               ["e", "f", "g", "h"]])

    def test_chunksize(self):
        text = "".join(f"{i}\tb\tc\td\n" for i in range(5))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "x.AVL"
            path.write_text(text, encoding="utf-8")
            chunks = list(read_fixed_field_tsv(path, 4, chunksize=2))
        self.assertEqual([len(c) for c in chunks], [2, 2, 1])

    def test_incomplete_tail_is_dropped_with_warning(self):
        with self.assertLogs("marketing_qa.contract.avl_reader", level="WARNING"):
            rows = self._rows("a\tb\tc\td\n残\t缺\n")
        self.assertEqual(len(rows), 1)

    def test_invalid_arguments(self):
        with self.assertRaises(ValueError):
            self._rows("a\n", num_fields=0)

    def test_sample_contract(self):
        rows = self._rows(SAMPLE.read_text(encoding="utf-8"), num_fields=38, chunksize=2)
        self.assertEqual(len(rows), 6)
        self.assertTrue(all(len(r) == INPUT_COLUMN_COUNT for r in rows))
        self.assertEqual([r[0][:3] for r in rows],
                         ["301", "401", "302", "101", "103", "102"])
        # 样例刻意包含字段内换行：物理行数多于逻辑记录数
        self.assertGreater(len(SAMPLE.read_text(encoding="utf-8").splitlines()), len(rows))


if __name__ == "__main__":
    unittest.main()
