import pytest

from roller_profile_template import resize_profiles


def test_resize_profiles_stretches_only_axial_spans_and_preserves_end_arc():
    bridge = {'kind': 'line', 'start': (-348.5, 25, 0), 'end': (348.5, 25, 0)}
    fillet = {'kind': 'arc', 'start': (348.5, 25, 0), 'end': (350.5, 23, 0),
              'center': (348.5, 23, 0), 'direction': -1}

    updated, = resize_profiles([[bridge, fillet]], 720, 790)
    assert updated[0]['start'] == (-383.5, 25, 0)
    assert updated[0]['end'] == (383.5, 25, 0)
    assert updated[1] == {'kind': 'arc', 'start': (383.5, 25, 0), 'end': (385.5, 23, 0),
                          'center': (383.5, 23, 0), 'direction': -1}
    assert fillet['center'] == (348.5, 23, 0)


def test_resize_profiles_rejects_unmapped_center_geometry():
    diagonal = {'kind': 'line', 'start': (-348.5, 23, 0), 'end': (348.5, 25, 0)}
    with pytest.raises(ValueError, match='非轴向'):
        resize_profiles([[diagonal]], 720, 790)
