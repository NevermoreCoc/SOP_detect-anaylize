"""笔框后处理：去掉被可信整笔框包住的碎片框，输入是合成的检测框。

框与置信度都由测试自己编，只验证抑制规则、返回顺序与不就地改入参，不代表模型检测精度。
边界：只处理笔这一类；其他类别与互不包含的框原样保留。
"""
import unittest

from edge.core.facts.postprocess import suppress_pen_fragments


def box(bounds, confidence=.9, class_id=14):
    """合成一个检测框；class_id 默认用笔的类别编号。"""
    return {'class_id':class_id,'bbox_xyxy':bounds,'confidence':confidence}


class PenPostprocessTests(unittest.TestCase):
    """笔框抑制：整笔框保留、碎片被移除，其余情况一律不动。"""

    def test_credible_whole_pen_survives_higher_scoring_part(self):
        """验证整笔框即使分数低于内部碎片也保留，碎片被移除，且传入的列表未被就地修改。"""
        whole = box([0,0,20,100],.59)
        part = box([1,1,19,45],.73)
        original = [part,whole]
        kept,removed = suppress_pen_fragments(original)
        self.assertEqual(kept,[whole])
        self.assertEqual(removed[0]['prediction'],part)
        self.assertEqual(original,[part,whole])

    def test_separate_pens_are_not_restricted_to_single_instance(self):
        """验证两支互不包含的笔都保留，不做单实例限制。"""
        predictions = [box([0,0,20,100]),box([25,0,45,100])]
        kept,removed = suppress_pen_fragments(predictions)
        self.assertEqual(kept,predictions)
        self.assertFalse(removed)

    def test_low_confidence_large_box_does_not_remove_strong_small_box(self):
        """验证大框置信度低时不会移除分数更高的小框。"""
        predictions = [box([0,0,20,100],.3),box([1,1,19,45],.9)]
        kept,removed = suppress_pen_fragments(predictions)
        self.assertEqual(kept,predictions)
        self.assertFalse(removed)

    def test_other_categories_and_nearby_uncontained_boxes_are_preserved(self):
        """验证其他类别与互不包含的邻近框都不被当作碎片处理。"""
        predictions = [box([0,0,20,100],class_id=2),box([1,1,19,45],class_id=2),
                       box([40,0,60,100]),box([55,0,75,40])]
        kept,removed = suppress_pen_fragments(predictions)
        self.assertEqual(kept,predictions)
        self.assertFalse(removed)


if __name__=='__main__':
    unittest.main()
