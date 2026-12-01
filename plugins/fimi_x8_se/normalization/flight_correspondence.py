"""Match recordings using native boot counters and complete navigation sequences."""

from bisect import bisect_left
from collections import defaultdict
from math import asin, cos, isfinite, radians, sin, sqrt
from statistics import median

from plugins.fimi_x8_se.normalization.validation import BOX_POSITION, FC_HEART, FC_POSITION, _anchor_group, _check_observation, _identity, _key, _original_order_known, _profile_confirmed, _reference, _valid_observation_layout, _snapshot_fields, PROFILE_PREFIX, profile_rules, _layout_evidence_matches


def distance(a, b):
    p, q = radians(a[0]), radians(b[0])
    h = sin((q-p)/2)**2 + cos(p)*cos(q)*sin(radians(b[1]-a[1])/2)**2
    return 12742000 * asin(sqrt(min(1, h)))


def _valid_position(lat, lon):
    return (type(lat) in (int, float) and type(lon) in (int, float)
            and isfinite(lat) and isfinite(lon) and abs(lat) <= 90 and abs(lon) <= 180
            and (lat != 0 or lon != 0))


def score(nav, device, shift, *, times=None):
    """Require every device fix to be covered, without extrapolating a BOX gap."""
    if times is None:
        times = [p[0] for p in nav]
    errors, pairs = [], []
    for point in device:
        t = point[0] + shift
        i = bisect_left(times, t)
        if i < len(nav) and abs(times[i]-t) < 1e-5:
            left = right = nav[i]
        elif i == 0 or i == len(nav):
            return None
        else:
            left, right = nav[i-1:i+1]
            if right[0]-left[0] > 2 or right[0] <= left[0]:
                return None
        ratio = 0 if left is right else (t-left[0])/(right[0]-left[0])
        pos = tuple(left[k] + ratio*(right[k]-left[k]) for k in (1, 2))
        errors.append(distance(pos, point[1:3]))
        pairs.append((left[3], right[3], point[3]))
    return (median(errors), errors, pairs) if len(errors) >= 10 else None


def _copied_positions(exact, device, shift):
    """Find exact-coordinate counterparts without scanning stationary runs.

    Navigation is already strictly ordered by time. The two neighbours of the
    insertion point include the nearest timestamp; evaluate the original
    subtraction expression so the inclusive two-second boundary stays exact.
    """
    copied = []
    for point in device:
        times = exact.get(point[1:3], ())
        index = bisect_left(times, point[0] + shift)
        if ((index < len(times) and abs(times[index] - point[0] - shift) <= 2)
                or (index > 0 and abs(times[index - 1] - point[0] - shift) <= 2)):
            copied.append(point)
    return copied


class FlightCorrespondence:
    def __init__(self):
        self.boxes = defaultdict(list)
        self.apps = defaultdict(lambda: {"heart": [], "position": []})
        self.sources = {}
        self.matches = {}
        self.sessions = {}
        self.rejected = []

    def observe(self, row):
        structure = row['record_ref']['structure'].get('record_structure')
        if structure not in (BOX_POSITION, FC_HEART, FC_POSITION):
            return
        if not _profile_confirmed(row) or not _original_order_known(row):
            return
        identity = _identity(row['record_ref']['locator'])
        digest = row['record_ref']['source'].get('source_sha256')
        if identity is None or not isinstance(digest, str) or len(digest) != 64:
            return
        values = {}
        snapshots = _snapshot_fields(row)
        profile = row['profile_id'].removeprefix(PROFILE_PREFIX + '.')
        rules = profile_rules(profile, row['mapping_version'])
        if (structure not in rules or not _layout_evidence_matches(
                row['record_ref']['structure'], profile, row['platform'], snapshots)):
            return
        for observation in row['observations']:
            name = observation['common_field']
            if name not in ('raw_boot_elapsed', 'raw_log_elapsed', 'raw_latitude', 'raw_longitude'):
                continue
            if observation.get('role') != 'state_sample.' + name:
                continue
            if (_check_observation(observation, snapshots)
                    or not _valid_observation_layout(rules[structure], observation)):
                continue
            if observation.get('raw_value_encoding') == 'native':
                values[name] = observation.get('raw_value')
        proof = {'identity': list(identity), 'sha256': digest}
        self.sources[identity] = proof
        reference = _reference(row)
        if structure == BOX_POSITION:
            boot = values.get('raw_boot_elapsed')
            lat, lon = values.get('raw_latitude'), values.get('raw_longitude')
            if type(boot) is int and boot >= 0 and _valid_position(lat, lon):
                self.boxes[identity].append((boot/1000, lat, lon, reference))
            return
        group = _anchor_group(row)
        elapsed = values.get('raw_log_elapsed')
        if group is None or type(elapsed) is not int or elapsed < 0:
            return
        app = self.apps[identity]
        app['row'] = row
        app['group'] = group
        if structure == FC_HEART:
            boot = values.get('raw_boot_elapsed')
            if type(boot) is int and boot >= 0:
                app['heart'].append((elapsed/1000, boot/10, reference))
        else:
            lat, lon = values.get('raw_latitude'), values.get('raw_longitude')
            if _valid_position(lat, lon):
                app['position'].append((elapsed/1000, lat, lon, reference,
                                        row['record_ref']['source_sequence']))

    def confirm(self, anchors):
        self.matches.clear()
        self.sessions.clear()
        self.rejected.clear()
        claims = defaultdict(list)
        navigation = None
        navigation_checks = {}
        for identity, app in self.apps.items():
            anchor, _ = anchors.get(app['row'])
            if anchor is None or len(app['heart']) < 10:
                continue
            definition = anchor['definition']
            # The matched relay establishes the whole recording's positive
            # receipt clock, including samples preceding its first relay marker.
            # Negative leading cache records were excluded at observation time.
            hearts = app['heart']
            positions = app['position']
            if len(hearts) < 10 or len(positions) < 10:
                continue
            offsets = [p[1]-p[0] for p in hearts]
            # 0.1 s native quantization plus receipt jitter. Resets refuse a clock.
            if max(offsets)-min(offsets) > .2 or any(b[1] < a[1] for a,b in zip(hearts, hearts[1:])):
                continue
            boot_minus_elapsed = median(offsets)
            device = [p[:4] for p in positions]
            candidates = []
            if navigation is None:
                navigation = {
                    box: (nav, [point[0] for point in nav])
                    for box, nav in self.boxes.items()
                    if len(nav) >= 10 and not any(b[0] <= a[0] for a, b in zip(nav, nav[1:]))
                }
            for box, (nav, times) in navigation.items():
                trials = []
                for delta in (-.2, -.15, -.1, -.05, 0, .05, .1, .15, .2):
                    result = score(nav, device, boot_minus_elapsed+delta, times=times)
                    if result is not None and result[0] <= 1:
                        trials.append((result[0], delta, result))
                if not trials:
                    continue
                cost, delta, result = min(trials, key=lambda x: x[:2])
                # Invalid navigation can still identify a recording by a long,
                # diverse exact coordinate sequence; never publish it as a path.
                if box not in navigation_checks:
                    jumps = any(distance(a[1:3], b[1:3]) > 100000 and b[0]-a[0] < 2
                                for a,b in zip(nav,nav[1:]))
                    exact = defaultdict(list)
                    if jumps:
                        for point in nav:
                            exact[point[1:3]].append(point[0])
                    navigation_checks[box] = jumps, exact
                jumps, exact = navigation_checks[box]
                if jumps:
                    copied = _copied_positions(exact, device, boot_minus_elapsed)
                    if len(copied) < .7*len(device) or len({p[1:3] for p in copied}) < 10:
                        continue
                proof = {
                    'rule': 'fimi.native_boot_complete_navigation.v1',
                    'aircraft': self.sources[box], 'device': self.sources[identity],
                    'app_anchor': anchor,
                    'anchor_tolerances_ms': (dict(anchors.tolerance)
                                             if isinstance(anchors.tolerance, dict) else anchors.tolerance),
                    'utc_minus_boot_s': definition['A_ms']/1000-boot_minus_elapsed,
                    'receipt_uncertainty_s': .2,
                    'clock_valid_boot_span_s': [min(p[1] for p in hearts)-.2,
                                               max(p[1] for p in hearts)+.2],
                    'heartbeat_count': len(hearts), 'heartbeat_spread_s': max(offsets)-min(offsets),
                    'heartbeat_records': [p[2] for p in hearts],
                    'position_count': len(device), 'coverage': 1.0, 'median_m': cost,
                    'clock_refinement_s': delta, 'position_records': result[2],
                    'navigation_unusable': jumps,
                    'native_device_session': app['row']['record_ref']['session_id'],
                    'app_scope': app['group'][0],
                }
                candidates.append((box, proof))
            # Never select the nearest among several plausible recordings.
            if len(candidates) != 1:
                self.rejected.append({'source': identity, 'candidate_count': len(candidates)})
                continue
            box, proof = candidates[0]
            claims[box].append((identity, app, proof))
        for box, entries in claims.items():
            # Identical registered copies are not independent competing flights.
            groups = {(self.sources[entry[0]]['sha256'],
                       entry[2]['native_device_session'],
                       entry[2]['app_anchor']['definition']['A_ms']) for entry in entries}
            if len(groups) != 1:
                continue
            for identity, app, proof in entries:
                proof['key'] = 'fimi.flight.' + _key([self.sources[box], sorted(groups)])
                self.matches[identity] = proof
                self.sessions[app['group'][0], proof['native_device_session']] = proof
            self.matches[box] = entries[0][2]

    def proof_for(self, row, companion=None):
        proof = self.matches.get(_identity(row['record_ref']['locator']))
        if proof is not None or companion is None:
            return proof
        return self.sessions.get((row['record_ref']['structure'].get('app_evidence_scope'),
                                  companion['session_id']))
