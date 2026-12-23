"""Explicit sheet-metal export profiles and read-only shop DXF checks."""
from collections import Counter
import math
from pathlib import Path


def sheet_export_options(purpose):
    if purpose=='cutting':return 1
    if purpose=='bend_reference':return 1|4
    raise ValueError('choose cutting or bend_reference; reference sketches are never cutting paths')


def export_native_flat(part_doc,model_path,target,*,purpose,alignment,empty_views):
    mask=sheet_export_options(purpose)
    method=getattr(part_doc,'ExportToDWG2',None)
    if not callable(method):raise RuntimeError('ExportToDWG2 unavailable; refusing ambiguous legacy export options')
    # Automation method, not the unsupported in-process IExportToDWG2 pointer API.
    ok=method(str(target),str(model_path),1,True,alignment,False,False,mask,empty_views)
    if not ok:raise RuntimeError('native flat export returned false; no legacy format fallback')
    return {'method':'IPartDoc.ExportToDWG2','purpose':purpose,'options':mask,
            'sketches_included':False,'hidden_edges_included':False,'manufacturing_approved':False}


def audit_cutting_dxf(path,*,expected_size_mm=None,tolerance_mm=.05):
    import ezdxf
    from ezdxf import bbox
    from dxf_extract.geometry import UNITS_TO_MM
    path=Path(path).resolve(strict=True)
    if path.suffix.lower()!='.dxf' or path.stat().st_size>50*1024*1024:raise ValueError('bounded DXF file required')
    if type(tolerance_mm) not in (int,float) or not math.isfinite(tolerance_mm) or tolerance_mm<=0:raise ValueError('positive tolerance required')
    doc=ezdxf.readfile(path);space=doc.modelspace();counts=Counter(e.dxftype() for e in space);issues=[]
    if len(space)>20000:raise ValueError('DXF audit entity budget exceeded')
    allowed={'LINE','ARC','CIRCLE','LWPOLYLINE','POLYLINE'}
    if set(counts)-allowed:issues.append('non_cutting_or_unresolved_entities')
    entities=[e for e in space if e.dxftype() in allowed]
    if not entities:issues.append('no_cutting_geometry')
    extents=bbox.extents(entities)
    size=None
    if extents.has_data:
        size=[float(extents.extmax[i]-extents.extmin[i]) for i in (0,1)]
    unit=UNITS_TO_MM.get(doc.units)
    if doc.units==0:issues.append('unit_header_unset')
    elif unit is None:issues.append('unsupported_dxf_units')
    factor=unit[0] if unit else 1
    from cutting_topology import audit_cutting_topology
    topology=audit_cutting_topology(entities,factor)
    issues.extend(topology['issues'])
    size_mm=[v*factor for v in size] if size else None
    scale_verified=False
    if expected_size_mm is not None:
        if (not isinstance(expected_size_mm,(list,tuple)) or len(expected_size_mm)!=2 or
            any(type(v) not in (int,float) or not math.isfinite(v) or v<=0 for v in expected_size_mm)):raise ValueError('two explicit positive native flat extents required')
        scale_verified=bool(size_mm) and all(math.isclose(a,b,rel_tol=0,abs_tol=tolerance_mm) for a,b in zip(sorted(size_mm),sorted(expected_size_mm)))
        if not scale_verified:issues.append('flat_numeric_scale_or_extent_mismatch')
    else:issues.append('native_flat_size_not_supplied')
    return {'status':'review_required' if issues else 'pass_pending_engineering_review','units_code':doc.units,
            'entity_types':dict(counts),'size_mm':size_mm,'numeric_scale_verified':scale_verified,'topology':topology,
            'issues':issues,'cad_executed':False,'manufacturing_approved':False}


def export_sheet_dxf_pair(part_doc, model_path, cutting, bend_reference):
    """Export the cutting contour separately from the shop bend reference."""
    paths = {'cutting': Path(cutting), 'bend_reference': Path(bend_reference)}
    if len({path.resolve() for path in paths.values()}) != 2 or any(path.exists() for path in paths.values()):
        raise FileExistsError('separate new paths are required for sheet exports')
    result = {}
    for purpose, path in paths.items():
        result[purpose] = export_native_flat(
            part_doc, model_path, path, purpose=purpose, alignment=None, empty_views=None)
        if not path.is_file() or not path.stat().st_size:
            raise RuntimeError(f'{purpose} DXF missing or empty')
    result['cutting_audit'] = audit_cutting_dxf(paths['cutting'])
    result['manufacturing_approved'] = False
    return result
