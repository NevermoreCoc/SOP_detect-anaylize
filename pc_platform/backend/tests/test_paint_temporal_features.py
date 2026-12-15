import unittest

from app.training.paint_temporal_features import clean_window_endpoints,scene_vector


class PaintTemporalFeaturesTests(unittest.TestCase):
    def test_unknown_frames_break_windows_instead_of_becoming_background(self):
        self.assertEqual(clean_window_endpoints([0,.1,.2,.3,.4],[14,14,None,14,14],length=3),[])

    def test_gaps_and_label_changes_are_not_compressed(self):
        self.assertEqual(clean_window_endpoints([0,.1,.4],[14,14,14],length=3),[])
        self.assertEqual(clean_window_endpoints([0,.1,.2],[14,14,11],length=3),[])

    def test_feature_contract_keeps_object_presence_when_hand_is_missing(self):
        metadata={f'{s}_{k}':0 for s in ['left','right'] for k in ['present','wrist_x','wrist_y']}
        vector=scene_vector(None,metadata,[{'class_id':13,'confidence':.9,'bbox_xyxy':[100,200,200,400]}])
        self.assertEqual(len(vector),168)
        self.assertTrue(any(vector[132:]))
        self.assertEqual(vector[:126],[0]*126)


if __name__=='__main__':unittest.main()
