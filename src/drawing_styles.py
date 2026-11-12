"""Read-only CAD style evidence. Color never determines manufacturing intent."""
from ezdxf.colors import aci2rgb


def looks_red(red, green, blue):
    # Same thresholds used by the existing CAD analyzer.
    if red >= 180 and red >= green * 1.7 and red >= blue * 1.7:
        return True
    return red >= 110 and red-green >= 80 and red-blue >= 80


def resolve_color(doc, entity, effective_layer, inherited_rgb=None):
    if entity.dxf.hasattr('true_color'):
        return list(entity.rgb), 'entity_true_color'
    index = int(entity.dxf.get('color', 256))
    if index == 0:
        return inherited_rgb, 'BYBLOCK' if inherited_rgb is not None else 'BYBLOCK_unresolved'
    if index == 256:
        if not doc.layers.has_entry(effective_layer):
            return None, 'BYLAYER_unresolved'
        layer = doc.layers.get(effective_layer)
        if layer.dxf.hasattr('true_color'):
            return list(layer.rgb), 'layer_true_color'
        index = abs(int(layer.dxf.color))
        source = 'layer_aci'
    else:
        source = 'entity_aci'
    if not 1 <= index <= 255:
        return None, 'invalid_aci'
    return list(aci2rgb(index)), source
