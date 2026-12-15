import unittest

from app.dataset.object_detection_postprocess import suppress_pen_fragments


def box(bounds, confidence=.9, class_id=14):
    return {'class_id':class_id,'bbox_xyxy':bounds,'confidence':confidence}


class PenPostprocessTests(unittest.TestCase):
    def test_credible_whole_pen_survives_higher_scoring_part(self):
        whole = box([0,0,20,100],.59)
        part = box([1,1,19,45],.73)
        original = [part,whole]
        kept,removed = suppress_pen_fragments(original)
        self.assertEqual(kept,[whole])
        self.assertEqual(removed[0]['prediction'],part)
        self.assertEqual(original,[part,whole])

    def test_separate_pens_are_not_restricted_to_single_instance(self):
        predictions = [box([0,0,20,100]),box([25,0,45,100])]
        kept,removed = suppress_pen_fragments(predictions)
        self.assertEqual(kept,predictions)
        self.assertFalse(removed)

    def test_low_confidence_large_box_does_not_remove_strong_small_box(self):
        predictions = [box([0,0,20,100],.3),box([1,1,19,45],.9)]
        kept,removed = suppress_pen_fragments(predictions)
        self.assertEqual(kept,predictions)
        self.assertFalse(removed)

    def test_other_categories_and_nearby_uncontained_boxes_are_preserved(self):
        predictions = [box([0,0,20,100],class_id=2),box([1,1,19,45],class_id=2),
                       box([40,0,60,100]),box([55,0,75,40])]
        kept,removed = suppress_pen_fragments(predictions)
        self.assertEqual(kept,predictions)
        self.assertFalse(removed)


if __name__=='__main__':
    unittest.main()
