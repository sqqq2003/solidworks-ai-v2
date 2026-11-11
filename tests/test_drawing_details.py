import copy
import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch, MagicMock
from ql5050px.drawing_details import (validate_details, find_edge, edge_catalog, insert_dimensions, fill_title_block,
                                    reference_dimensions_verified,title_block_verified)


def fixture():
    return {'source_sha256':'a'*64, 'dimensions':[
        {'id':'width','view':'front','kind':'horizontal','expected_mm':60,
         'source':'reviewed isolated profile','offset_mm':[0,20],
         'references':[{'model_point_mm':[-30,0,0]}, {'model_point_mm':[30,0,0]}]}],
        'title_block':{'number':{'value':'待确认','source':'not supplied','confirmed':False}}}


def edge(start, end):
    curve=NS(GetClosestPointOn=lambda *p:list(p)+[0], IsLine=lambda:True)
    return NS(GetCurve=lambda:curve, GetCurveParams2=lambda:[*start,*end,0,1])


class DrawingDetailsTests(unittest.TestCase):
    def test_reused_catalog_avoids_reenumeration_and_unrelated_closest_queries(self):
        short=edge([0,0,0],[.01,0,0]);long=edge([0,0,0],[.06,0,0])
        short.GetCurve().GetClosestPointOn=MagicMock(side_effect=AssertionError('unrelated edge queried'))
        get_edges=MagicMock(return_value=[short,long]);get_bodies=MagicMock(return_value=[NS(GetEdges=get_edges)])
        part=NS(GetBodies2=get_bodies);catalog=edge_catalog(part)
        self.assertIs(find_edge(part,[30,0,0],catalog=catalog),long)
        self.assertIs(find_edge(part,[40,0,0],catalog=catalog),long)
        self.assertEqual(get_bodies.call_count,1);self.assertEqual(get_edges.call_count,1)

    def angular_fixture(self):
        data=fixture();item=data['dimensions'][0]
        item['kind']='angular';item.pop('expected_mm');item['expected_degrees']=90
        return data

    def test_angle_uses_explicit_degrees_and_rejects_mixed_or_wrong_units(self):
        data=self.angular_fixture();validate_details(data,'a'*64)
        bad=copy.deepcopy(data);bad['dimensions'][0]['expected_mm']=90
        with self.assertRaises(ValueError):validate_details(bad,'a'*64)
        bad=copy.deepcopy(data);bad['dimensions'][0]['references'].pop()
        with self.assertRaises(ValueError):validate_details(bad,'a'*64)
        for angle in (0,180,float('nan')):
            bad=copy.deepcopy(data);bad['dimensions'][0]['expected_degrees']=angle
            with self.assertRaises(ValueError):validate_details(bad,'a'*64)

    def test_angular_coverage_requires_real_radian_readback(self):
        import math
        data=self.detail_evidence();details=self.angular_fixture();data['requested']['drawing_details']=details
        row=data['annotations'][0];row['requested']=details['dimensions'][0]
        row['model_dimension'].update(parameter_type=1,value_si=math.pi/2,unit_si='rad')
        self.assertTrue(reference_dimensions_verified(data))
        for key,value in [('value_si',90),('unit_si','m'),('parameter_type',0)]:
            bad=copy.deepcopy(data);bad['annotations'][0]['model_dimension'][key]=value
            self.assertFalse(reference_dimensions_verified(bad))

    def test_circular_arc_uses_geometric_endpoints_not_closest_extra_slots(self):
        point=[-28.82842712474619,16.32842712474619,0]
        curve=NS(GetClosestPointOn=lambda *p:list(p)+[.785398,0],IsLine=lambda:False,
                 IsCircle=lambda:True,CircleParams=[-.026,.0135,0,0,0,1,.004])
        arc=NS(GetCurve=lambda:curve,GetCurveParams2=lambda:[-.026,.0175,0,-.03,.0135,0,4.71238898038469,6.283185307179586])
        part=NS(GetBodies2=lambda *args:[NS(GetEdges=lambda:[arc])])
        self.assertIs(find_edge(part,point),arc)
        with self.assertRaisesRegex(RuntimeError,'found 0'):find_edge(part,[-23.171572875,16.328427125,0])

    def detail_evidence(self):
        details=fixture();item=details['dimensions'][0]
        value={'parameter_type':0,'value_si':.060,'unit_si':'m','overridden':False,
               'uses_document_units':True,'visibility_state':1}
        return {'requested':{'drawing_details':details},'source':{'sha256':'a'*64},
            'annotation_reopen_verified':True,'annotations':[
                {'kind':'model_dimension','drawing_reference_dimension':True,'reopened':True,
                 'requested':item,'model_dimension':value}],
            'title_block':{'fields':details['title_block'],'pending_template_fields':[]}}

    def test_explicit_coverage_cannot_be_replaced_with_stored_status_flag(self):
        data=self.detail_evidence();self.assertTrue(reference_dimensions_verified(data))
        for key,value in [('reopened',False),('drawing_reference_dimension',False)]:
            bad=copy.deepcopy(data);bad['annotations'][0][key]=value
            self.assertFalse(reference_dimensions_verified(bad))
        bad=copy.deepcopy(data);bad['annotations'][0]['model_dimension']['value_si']=.061
        self.assertFalse(reference_dimensions_verified(bad))
        data['annotations']*=2;self.assertFalse(reference_dimensions_verified(data))

    def test_title_requires_actual_reopened_fields_with_confirmation_labels(self):
        data=self.detail_evidence();self.assertFalse(title_block_verified(data))
        field=data['requested']['drawing_details']['title_block']['number']
        data['annotations'].append({'kind':'note','reopened':True,'text':'待确认（待确认）',
                                   'requested':{**field,'title_field':'number'}})
        self.assertTrue(title_block_verified(data))
        data['annotations'][-1]['text']='FAKE-APPROVED'
        self.assertFalse(title_block_verified(data))

    def test_valid_details_are_bound_to_exact_source(self):
        self.assertEqual(validate_details(fixture(),'a'*64),fixture())
        with self.assertRaisesRegex(ValueError,'hash'):validate_details(fixture(),'b'*64)

    def test_unknown_fields_and_bad_reference_cannot_be_silently_ignored(self):
        for location,key,value in [('root','unknown',True),('dimension','text','60'),
                                   ('reference','name','guessed edge')]:
            data=fixture()
            target={'root':data,'dimension':data['dimensions'][0],
                    'reference':data['dimensions'][0]['references'][0]}[location]
            target[key]=value
            with self.assertRaises(ValueError):validate_details(data,'a'*64)

    def test_missing_sources_nonfinite_coordinates_duplicate_ids_rejected(self):
        for key,value in [('source',''),('expected_mm',float('nan')),('offset_mm',[0,float('inf')]),('view','back')]:
            data=fixture();data['dimensions'][0][key]=value
            with self.assertRaises(ValueError):validate_details(data,'a'*64)
        data=fixture();data['dimensions']*=2
        with self.assertRaisesRegex(ValueError,'unique'):validate_details(data,'a'*64)

    def test_untrusted_title_cannot_insert_property_expressions_or_multiline(self):
        for value in ('$PRP:"secret"','one\ntwo',''):
            data=fixture();data['title_block']['number']['value']=value
            with self.assertRaises(ValueError):validate_details(data,'a'*64)

    def test_collinear_extension_is_not_a_trimmed_edge(self):
        short=edge([0,0,0],[.01,0,0]);long=edge([0,0,0],[.06,0,0])
        part=NS(GetBodies2=lambda *args:[NS(GetEdges=lambda:[short,long])])
        self.assertIs(find_edge(part,[30,0,0]),long)

    def test_ambiguous_edge_refuses_instead_of_choosing_first(self):
        item=edge([0,0,0],[.06,0,0])
        part=NS(GetBodies2=lambda *args:[NS(GetEdges=lambda:[item,item])])
        with self.assertRaisesRegex(RuntimeError,'found 2'):find_edge(part,[30,0,0])

    def test_native_wrong_value_or_override_fails(self):
        drawing=MagicMock();view=NS(SelectEntity=lambda *a:True, Position=[.1,.1])
        item=fixture()['dimensions'][0]
        for overrides,value in [(False,.059),(True,.060)]:
            with patch('ql5050px.drawing_details.find_edge',return_value=NS()), patch(
                    'ql5050px.model_dimensions.display_dimension_value',return_value={
                        'parameter_type':0,'unit_si':'m','overridden':overrides,'value_si':value}):
                with self.assertRaisesRegex(RuntimeError,'expectation'):
                    insert_dimensions(NS(guard=lambda:None),drawing,NS(GetBodies2=lambda *a:[]),{'front':view},[item],{'annotations':[]})

    def test_unknown_template_remains_pending(self):
        drawing=NS(GetFirstView=lambda:NS(GetAnnotations=lambda:[]))
        result=fill_title_block(drawing,fixture()['title_block'])
        self.assertEqual(result['pending_template_fields'],['number'])
        self.assertFalse(result['manufacturing_approved'])


if __name__=='__main__':unittest.main()
