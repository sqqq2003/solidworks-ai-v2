import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch
from ql5050px.drawing_verification import verify_annotation_evidence


def annotation(name='note',text='test',position=(.03,.38,0)):
    return NS(GetName=lambda:name,GetType=lambda:6,GetPosition=lambda:position,
              GetSpecificAnnotation=lambda:NS(GetText=lambda:text))


def drawing(*groups):
    next_view=None
    for i,group in reversed(list(enumerate(groups))):
        next_view=NS(GetName2='view'+str(i),GetAnnotations=group,GetNextView=next_view)
    return NS(GetFirstView=next_view)


class AnnotationIdentityTests(unittest.TestCase):
    def dimension_fixture(self):
        value={'full_name':'RD1@front@Untitled.Drawing','parameter':'RD1@front',
               'parameter_type':0,'value_si':.06,'unit_si':'m','overridden':False,
               'uses_document_units':True,'visibility_state':1}
        expected={'kind':'model_dimension','name':'RD1','type':4,'position_mm':[30,380,0],
                  'model_dimension':value,'drawing_reference_dimension':True}
        native=NS(GetName=lambda:'RD1',GetType=lambda:4,GetPosition=lambda:(.03,.38,0),
                  GetSpecificAnnotation=lambda:NS())
        return expected,native,value

    def test_drawing_saveas_suffix_changes_but_parameter_value_and_state_stay_verified(self):
        expected,native,value=self.dimension_fixture()
        saved={**value,'full_name':'RD1@front@plate-TRIAL.Drawing'}
        with patch('ql5050px.model_dimensions.display_dimension_value',return_value=saved):
            row=verify_annotation_evidence(drawing([native]),[expected])[0]
        self.assertTrue(row['reopened'])
        self.assertEqual(row['model_dimension']['full_name'],saved['full_name'])
        self.assertEqual(row['creation_model_dimension']['full_name'],value['full_name'])

    def test_drawing_suffix_exception_does_not_allow_value_override_or_view_changes(self):
        expected,native,value=self.dimension_fixture()
        for field,changed in [('value_si',.061),('overridden',True),('parameter','RD1@top'),
                              ('uses_document_units',False),('visibility_state',3)]:
            actual={**value,'full_name':'RD1@front@plate.Drawing',field:changed}
            with patch('ql5050px.model_dimensions.display_dimension_value',return_value=actual):
                with self.assertRaisesRegex(RuntimeError,'differs'):
                    verify_annotation_evidence(drawing([native]),[expected])

    def test_imported_model_dimension_full_name_remains_strict(self):
        expected,native,value=self.dimension_fixture();expected.pop('drawing_reference_dimension')
        with patch('ql5050px.model_dimensions.display_dimension_value',return_value={**value,'full_name':'changed'}):
            with self.assertRaisesRegex(RuntimeError,'differs'):
                verify_annotation_evidence(drawing([native]),[expected])

    expected=[dict(name='note',kind='note',type=6,position_mm=[30,380,0],text='test')]
    def test_same_native_object_repeated_across_views_is_not_duplicate(self):
        note=annotation()
        self.assertTrue(verify_annotation_evidence(drawing([note],[note]),self.expected)[0]['reopened'])
    def test_unrelated_duplicate_template_names_do_not_block_expected_note(self):
        self.assertTrue(verify_annotation_evidence(drawing([annotation('template')],[annotation('template'),annotation()]),self.expected))
    def test_different_objects_with_identical_expected_evidence_remain_ambiguous(self):
        with self.assertRaisesRegex(RuntimeError,'ambiguous'):
            verify_annotation_evidence(drawing([annotation()],[annotation()]),self.expected)
    def test_same_name_with_different_position_is_disambiguated_by_full_evidence(self):
        self.assertTrue(verify_annotation_evidence(drawing([annotation(position=(0,0,0))],[annotation()]),self.expected))
    def test_changed_text_and_position_remain_failures(self):
        for note in (annotation(text='changed'),annotation(position=(0,0,0))):
            with self.assertRaisesRegex(RuntimeError,'differs'):verify_annotation_evidence(drawing([note]),self.expected)
    def test_missing_note_remains_failure(self):
        with self.assertRaisesRegex(RuntimeError,'missing'):verify_annotation_evidence(drawing([annotation('other')]),self.expected)
