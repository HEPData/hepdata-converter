from bisect import bisect_left, bisect_right
from copy import deepcopy
from fractions import Fraction
import logging

from hepdata_converter.common import Option
from hepdata_converter.writers.array_writer import ArrayWriter, ObjectWrapper
import yoda, yaml, math, re

log = logging.getLogger(__name__)


def _pattern_check(name, patterns, unpatterns):
    import re
    if patterns:
        if not isinstance(patterns, (list,tuple)):
            patterns = [patterns]
        ## Compile on the fly: works because compile(compiled_re) -> compiled_re
        if not any(re.compile(patt).search(name) for patt in patterns):
            return False
    if unpatterns:
        if not isinstance(unpatterns, (list,tuple)):
            unpatterns = [unpatterns]
        ## Compile on the fly: works because compile(compiled_re) -> compiled_re
        if any(re.compile(patt).search(name) for patt in unpatterns):
            return False
    return True


def _axis_label(x, minus=0, plus=0):
    return f'{x - minus} - {x + plus}' if minus and plus else str(x).replace('\n', ' ')


def _printed(edge):
    return float(f'{edge:.6e}')


def _same_text_edge(a, b):
    # Close values on opposite sides of a rounding cut are distinct
    # separators for the text reader, even when they come from other rows.
    return math.isclose(a, b) and _printed(a) == _printed(b)


def _decimal_error_edge(entry, key):
    """Round the endpoint once, using the input decimals to resolve text cuts."""
    center = Fraction(str(entry['value']))
    direction = -1 if key == 'low' else 1
    choose = min if key == 'low' else max

    def absolute(value):
        if isinstance(value, str) and '%' in value:
            return center * Fraction(value.replace('%', '')) / 100
        return Fraction(str(value)) if value != '' else 0

    # Match the directional envelope in ArrayWriter.calculate_total_errors.
    squared, width = 0, 0.
    for error in entry['errors']:
        if 'asymerror' in error:
            sides = error['asymerror']
            part = choose(0, absolute(sides['minus']), absolute(sides['plus']))
        elif 'symerror' in error:
            part = absolute(error['symerror'])
        else:
            continue
        squared += part ** 2
        width = math.hypot(width, float(part))

    # Reflect lower edges so we need only round origin + width. Use the
    # difference of squares near cancellation. This approximation locates
    # the neighboring text values but does not decide between them.
    origin = direction * center
    estimate = Fraction(width)
    if origin < 0:
        point = (squared - origin ** 2) / (estimate - origin)
    else:
        point = origin + estimate
    if not point:
        return 0.
    exponent = int(f'{float(point):.15e}'.split('e')[1])
    step = Fraction(10) ** (exponent - 6)
    left = (point // step) * step
    cut = left + step / 2

    # Compare with the midpoint without rounding a square root. An
    # exact decimal tie must print like the same explicit input limit.
    gap = cut - origin
    if gap >= 0 and squared == gap ** 2:
        return float(direction * cut)
    if gap < 0 or squared > gap ** 2:
        left += step
    return float(direction * left)


def _text_error_edge(center, offset, entry, key):
    edge = center + offset
    if not math.isfinite(edge):
        raise ValueError('Cannot write non-finite independent error bounds to YODA')
    try:
        rounded = _decimal_error_edge(entry, key)
    except ValueError:
        # A custom parser can supply a non-numeric error or center.
        return edge
    limit = float(entry[key])
    # Two distinct bounds can print alike. Keep them separate until
    # the range-label check can detect the otherwise ambiguous axis.
    if math.isclose(edge, limit) and _printed(rounded) == _printed(limit):
        return limit
    return edge if _printed(rounded) == _printed(edge) else rounded


def _flow_edges(edges, values, rows, centers, same_edge):
    """Clip errors at shared thresholds without clipping another slice's bins."""
    under = {float(values[i]['high']) for i, x in zip(rows, centers) if x == -math.inf}
    over = {float(values[i]['low']) for i, x in zip(rows, centers) if x == math.inf}
    low = min(under, default=-math.inf)
    high = max(over, default=math.inf)
    # Opposite flows may land in the same bin when another slice extends
    # past both limits. Keep their boundaries even when they cannot clip it.
    paired = {t for t in under | over if low <= t <= high} if under and over else set()
    regular = [values[i] for i, x in zip(rows, centers) if math.isfinite(x)]
    if any(v['low'] < low for v in regular):
        low = -math.inf
    if any(v['high'] > high for v in regular):
        high = math.inf

    if math.isfinite(low) or math.isfinite(high):
        # Clip reconstructed errors at the flow thresholds. A nearby
        # declared limit can be a genuine gap in the full-precision file.
        declared = {v[k] for v in regular for k in ('low', 'high')}
        edges = [e for e in edges if low < e < high
                 and (e in declared or not (same_edge(e, low) or same_edge(e, high)))]
        # An integral first edge would select a discrete YODA axis.
        edges.extend(float(e) for e in (low, high) if math.isfinite(e))
        if len(edges) == 1:
            # Only one flow row is populated. Recover the other end of
            # the empty regular axis from the masked bins' declared limits.
            limits = [v[k] for v in values for k in ('low', 'high')
                      if low < v[k] < high]
            if limits:
                edges.append(float(max(limits) if math.isfinite(low) else min(limits)))
    edges.extend(paired.difference(edges))
    return edges


def _continuous_indices(edges, centers, values, rows, text, axis=None):
    """Choose the open side of each threshold on the actual output grid."""
    local = []
    interior = False
    shared = text and any(math.isinf(x) for x in centers)
    boundaries = list(map(_printed, edges)) if text else edges
    for row, x in zip(rows, centers):
        if math.isfinite(x):
            index = axis.index(x) if axis is not None else bisect_right(edges, x)
            if text:
                # Check for collisions and assign cells on the same grid
                # the reader sees, even before inserting new separators.
                value = values[row]
                low, high = _printed(value['low']), _printed(value['high'])
                if low <= x < high:
                    index = bisect_right(boundaries, x)
                # A center can round out of a finite interval. Only plain
                # bins are guaranteed to supply both declared boundaries.
                elif (shared and 'errors' not in value and low < high
                      and value['low'] <= x < value['high']):
                    index = bisect_right(boundaries, low) if x < low else bisect_left(boundaries, high)
            local.append(index)
            continue
        # A different slice can turn a flow threshold into an interior edge.
        # A narrow gap may also disappear in text, but remain in HDF5.
        under = x == -math.inf
        threshold = float(values[row]['high' if under else 'low'])
        find = bisect_left if under else bisect_right
        index = find(boundaries, _printed(threshold) if text else threshold)
        interior |= index != (0 if under else len(edges))
        local.append(index)
    if interior and axis is not None:
        log.warning('YODA2 cannot represent all flow thresholds on a shared axis. '
                    'Interior flow measurements use the adjacent bin.')
    return local


def _text_edges(edges, values, rows):
    """Match the boundaries read back from YODA text."""
    # Keep one original limit for each printed edge. Internal error
    # subdivisions must agree with the reader's precision.
    declared = {values[i][k] for i in rows for k in ('low', 'high')}
    ordered = sorted(set(map(float, edges)))
    limits = {}
    for edge in ordered:
        if edge in declared:
            limits.setdefault(_printed(edge), edge)
    # Coincident error cuts alone need only one subdivision. Keep
    # collisions with declared limits visible to the range-label check.
    result = []
    for p in map(_printed, ordered):
        if p in limits:
            result.append(limits[p])
        elif not result or result[-1] != p:
            result.append(p)
    return result


def _error_neighbor(edges, index, center, low, high):
    """Return the original error bin if it still intersects the printed interval."""
    raw = bisect_right(edges, center)
    if abs(raw - index) == 1 and 0 < raw < len(edges):
        edge = _printed(edges[min(raw, index)])
        if _printed(low) < edge < _printed(high):
            return raw
    return None


class _RangeAxis(dict):
    """A converted text axis with the original labels for custom-parser rows."""

    def __init__(self, axis, original):
        super().__init__(axis)
        self.labels = [_axis_label(v['value']) if 'low' not in v else None for v in original['values']]
        # Percentage errors require numeric centers on the working copy.
        ObjectWrapper.is_number_var(self)


class _ExplicitAxis(dict):
    """Numeric bins with independent errors or flow thresholds in a text export."""

    @staticmethod
    def _has_disjoint_pair(intervals):
        # The smallest upper and largest lower limit witness a disjoint
        # pair, even if another interval overlaps both on this axis.
        return (len(intervals) > 1 and
                min(high for low, high in intervals) <= max(low for low, high in intervals))

    def split_edges(self, edges, cells, rows, centers, dim):
        # A shared independent error envelope can hide disjoint measured bins.
        # Input limits, not bounds reconstructed from uncertainties, define
        # those bins. Use only the active rows of the current series.
        groups = {}
        flows = {}
        limits = set()
        printed = list(map(_printed, edges))
        values = [self['values'][i] for i in rows]
        for cell, value, center in zip(cells, values, centers):
            low, high = value['low'], value['high']
            if math.isinf(center):
                flows.setdefault(cell, set()).add((low, high))
                continue
            if not (math.isfinite(low) and math.isfinite(high) and low <= center < high):
                continue
            groups.setdefault(cell, set()).add((low, high))
            # A rounded error bound can put a finite measurement in a
            # flow bin, even when its raw center is inside the raw grid.
            grid = printed if _printed(low) <= center < _printed(high) else edges
            if not grid or not grid[0] <= center < grid[-1]:
                limits.update((low, high))

        # Extending a shared error envelope must preserve gaps between
        # otherwise disjoint intervals, including the preceding bin's end.
        if limits:
            ordered = sorted({pair for group in groups.values() for pair in group})
            if all(a[1] <= b[0] for a, b in zip(ordered, ordered[1:])):
                limits.update(edge for pair in ordered for edge in pair)

        # A wider slice may prevent clipping the grid at a flow threshold.
        # Restore it for a collision unless the original error bin is
        # still available to _separate_rounded_flows.
        if flows:
            occupied = set(cells)
            for cell, value, center in zip(cells, values, centers):
                if cell not in flows or cell not in groups or not math.isfinite(center):
                    continue
                raw = _error_neighbor(edges, cell[dim], center, value['low'], value['high'])
                if raw is None or cell[:dim] + (raw,) + cell[dim+1:] in occupied:
                    groups[cell].update(flows[cell])

        # Different pairs in one cell can be separated on different axes.
        split = {cell for cell, bins in groups.items() if self._has_disjoint_pair(bins)}
        limits.update(edge for cell in split for pair in groups[cell] for edge in pair if math.isfinite(edge))
        if not limits:
            return edges

        # Keep the original edge for centers that fall outside their
        # interval after rounding. The other centers use printed edges.
        indexed = {_printed(edge): edge for edge in edges}
        for limit in sorted(limits):
            indexed.setdefault(_printed(limit), float(limit))
        refined = sorted(indexed.values())
        if not split:
            return refined
        # Both the final assignment and the reader's center lookup must
        # separate disjoint intervals. A raw cut can differ between groups
        # even when a single printed cut separates both groups correctly.
        indices = _continuous_indices(refined, centers, self['values'], rows, text=True)
        printed = sorted(indexed)
        assigned = {}
        for cell, value, center, index in zip(cells, values, centers, indices):
            if cell not in split or not math.isfinite(center):
                continue
            if not 0 < index < len(refined):
                return None
            interval = value['low'], value['high']
            for i, location in enumerate((index, bisect_right(printed, center))):
                assigned.setdefault((cell, i, location), set()).add(interval)
        if any(self._has_disjoint_pair(bins) for bins in assigned.values()):
            return None
        return refined


class EstimateYodaClass(ObjectWrapper):
    dim = -1
    _estimate_classes = [yoda.core.Estimate0D, yoda.core.Estimate1D, yoda.core.Estimate2D, yoda.core.Estimate3D]

    @classmethod
    def get_estimate_cls(cls):
        return cls._estimate_classes[cls.dim]

    @classmethod
    def match(cls, independent_variables_map, dependent_variable):
        if not ObjectWrapper.match(independent_variables_map, dependent_variable):
            return False
        elif len(independent_variables_map) == cls.dim:
            for independent_variable in independent_variables_map:
                if not independent_variable['values']:
                    return False
            return True
        return False

    def _set_error_breakdown(self, idx, estimate):
        if idx not in self.err_breakdown:
            return
        errs = self.err_breakdown[idx]
        nSources = len(errs.keys())
        for source, vals in errs.items():
            if not vals:  continue
            label = source
            if label.upper() == "TOTAL" or \
                (nSources == 1 and source == 'error'):
                label = '' # total uncertainty
            errUp = vals['up']
            errDn = vals['dn']
            estimate.setErr([errDn, errUp], label)

    def _range_labels(self, dim, edges, cells, rows):
        """Keep numeric bins unless YODA would merge rows or print duplicate edges."""
        axis = self.independent_variable_map[dim]
        labels = [axis.labels[i] for i in rows]
        centers = self.xval[dim]
        for i, x in enumerate(centers):
            if labels[i] is None:
                labels[i] = _axis_label(x, self.xerr_minus[dim][i], self.xerr_plus[dim][i])

        if (all(edges[0] <= x < edges[-1] for x in centers)
                and len({f'{e:.6e}' for e in edges}) == len(edges)
                and len(set(zip(cells, labels, centers))) == len(set(cells))):
            return None

        # Distinct centers can have the same error envelope.
        if len(set(zip(labels, centers))) > len(set(labels)):
            labels = [f'{x} ({label})' for x, label in zip(centers, labels)]
        return labels

    def _continuous_axis(self, dim, values, rows, checked):
        active = [values[row] for row in rows]
        same_edge = _same_text_edge if checked else math.isclose
        has_flow = any(v['low'] == -math.inf or v['high'] == math.inf for v in active)
        edges, points = [], []
        for i, entry in enumerate(active):
            # A finite representative value does not close a flow bin.
            if entry['low'] == -math.inf or entry['high'] == math.inf:
                if not (math.isfinite(entry['low']) or math.isfinite(entry['high'])):
                    raise ValueError('A YODA flow bin needs a finite threshold')
                points.append(-math.inf if entry['low'] == -math.inf else math.inf)
                continue
            try:
                x = float(self.xval[dim][i])
            except ValueError:
                x = 0.5*(float(entry['high']) + float(entry['low']))
            if not math.isfinite(x):
                raise ValueError('Cannot write non-finite independent center in a finite YODA bin')
            points.append(x)

            # Even one inferred half-width can split a shared endpoint
            # across a rounding cut. Plain bins already have both limits.
            if (checked and ('value' not in entry or not entry.get('errors'))
                    or has_flow and 'errors' not in entry):
                edges.extend((float(entry['low']), float(entry['high'])))
                continue
            for offset, key in ((-float(self.xerr_minus[dim][i]), 'low'), (float(self.xerr_plus[dim][i]), 'high')):
                if checked:
                    edges.append(_text_error_edge(x, offset, entry, key))
                    continue
                edge = x + offset
                if has_flow and same_edge(edge, entry[key]):
                    edge = float(entry[key])
                if not any(same_edge(edge, other) for other in edges):
                    edges.append(edge)
        if has_flow:
            edges = _flow_edges(list(dict.fromkeys(edges)), values, rows, points, same_edge)
        return edges, points

    def _separate_rounded_flows(self, indices, positions, edges, rows, continuous):
        """Resolve only actual collisions on the final shared text grid."""
        cells = list(zip(*indices))
        occupied = set(cells)
        if len(occupied) == len(cells):
            return
        # A finite bin and an open interval can share a printed boundary
        # but require opposite sides of it. Other slices can use either side.
        moves = {}
        for dim in continuous:
            values = self.independent_variable_map[dim]['values']
            flows = {}
            for cell, x, row in zip(cells, positions[dim], rows):
                if math.isinf(x):
                    limit = values[row]['high' if x < 0 else 'low']
                    flows.setdefault(cell, set()).add((x, limit))
            if not flows:
                continue
            for i, (cell, x, row) in enumerate(zip(cells, positions[dim], rows)):
                if cell not in flows or not math.isfinite(x):
                    continue
                low, high = values[row]['low'], values[row]['high']
                if not low <= x < high or _printed(low) == _printed(high):
                    continue
                index = cell[dim]
                for side, limit in flows[cell]:
                    if side > 0 and high <= limit:
                        dest, end = index - 1, high
                    elif side < 0 and low >= limit:
                        dest, end = index + 1, low
                    else:
                        continue
                    if not 0 < dest < len(edges[dim]):
                        continue
                    # Keep opposite sides of a shared printed limit. If
                    # errors left the threshold off the grid, fall back
                    # to the original error bin only for a real collision
                    # and only where it intersects the finite interval.
                    edge = _printed(edges[dim][min(index, dest)])
                    if (_printed(end) == edge == _printed(limit)
                            or dest == _error_neighbor(edges[dim], index, x, low, high)):
                        moves.setdefault(i, list(cell))[dim] = dest
        # Never displace a measurement already at its own coordinate.
        # A repeat can move with the original row. Distinct coordinates
        # competing for the same destination must stay in place.
        targets = {}
        for i, move in moves.items():
            targets.setdefault(tuple(move), []).append(i)

        def same_coordinates(candidates):
            for dim, points in enumerate(positions):
                common = None
                for i in candidates:
                    value = self.independent_variable_map[dim]['values'][rows[i]]
                    low, high = value.get('low'), value.get('high')
                    possible = {(points[i], low, high)}
                    # The inferred half-width, binary average and decimal
                    # midpoint can differ. Accept these only for a missing
                    # center. Explicit positions must still agree exactly.
                    if dim in continuous and 'value' not in value and math.isfinite(points[i]):
                        possible.add((low * .5 + high * .5, low, high))
                        midpoint = (Fraction(str(low)) + Fraction(str(high))) / 2
                        possible.add((float(midpoint), low, high))
                    common = possible if common is None else common & possible
                    if not common:
                        return False
            return True

        for cell, candidates in targets.items():
            if cell in occupied:
                continue
            if len(candidates) > 1 and not same_coordinates(candidates):
                continue
            for i in candidates:
                for column, index in zip(indices, cell):
                    column[i] = index

    def _create_estimate(self):
        self.omitted_rows = []

        if not len(self.yval):
            return None

        if not self.dim:
            # no binning, just the Estimate0D
            rtn = yoda.core.Estimate0D()
            rtn.setVal(self.yval[0])
            self._set_error_breakdown(0, rtn)
            return rtn

        checked_dims = [d for d, axis in enumerate(self.independent_variable_map)
                        if isinstance(axis, (_RangeAxis, _ExplicitAxis))]
        coordinates = []
        # The point arrays omit non-numeric measurements in this series.
        # Declared bounds are indexed by the original input row.
        rows = [i for i, keep in enumerate(self.is_number_var(self.dependent_variable)) if keep]
        positions = []
        # Check whether axis type is continuous (float) or discrete (int, string).
        # Keep track of bin edges and, for continuous axes, of visible bin range.
        edges = []
        continuous = set()
        for dim_i in range(self.dim):
            # Check all independent values for given "d" irrespective of "y" in the identifier
            vals = self.independent_variable_map[dim_i]['values']
            allUpper = all('high' in vals[i] and isinstance(vals[i]['high'], (int,float)) for i in range(len(vals)))
            allLower = all('low'  in vals[i] and isinstance(vals[i]['low'],  (int,float)) for i in range(len(vals)))
            is_continuous = allUpper and allLower
            if is_continuous:
                continuous.add(dim_i)
                thisaxis, points = self._continuous_axis(dim_i, vals, rows, checked_dims)
                positions.append(points)
                if checked_dims:
                    thisaxis = _text_edges(thisaxis, vals, rows)
                    axis = self.independent_variable_map[dim_i]
                    if not isinstance(axis, _RangeAxis):
                        thisaxis = list(dict.fromkeys(thisaxis))
                    points = _continuous_indices(thisaxis, points, vals, rows, text=True)
                else:
                    thisaxis.sort()
            else:
                all_int = all(isinstance(v.get('value'), int) or
                              (isinstance(v.get('value'), float) and v['value'].is_integer()) for v in vals)
                if all_int:
                    points = [int(x) for x in self.xval[dim_i]]
                else:
                    points = [_axis_label(x, m, p) for x, m, p in
                              zip(self.xval[dim_i], self.xerr_minus[dim_i], self.xerr_plus[dim_i])]
                thisaxis = list(dict.fromkeys(points))
                positions.append(points)
            if checked_dims:
                coordinates.append(points)
            edges.append(thisaxis)

        # A repeated bin on one axis is safe if a sibling separates the rows.
        cells = list(zip(*coordinates))
        for dim in checked_dims:
            axis = self.independent_variable_map[dim]
            if isinstance(axis, _ExplicitAxis):
                refined = axis.split_edges(edges[dim], cells, rows, positions[dim], dim)
                if refined is not None:
                    edges[dim] = refined
                    continue
                labels = [f"{x} ({v['low']} - {v['high']})"
                          for x, v in zip(positions[dim], (axis['values'][i] for i in rows))]
            else:
                labels = self._range_labels(dim, edges[dim], cells, rows)
            if labels is not None:
                positions[dim] = labels
                continuous.discard(dim)
                edges[dim] = list(dict.fromkeys(labels))
        # YODA needs at least two distinct edges for a continuous axis.
        if any(len(set(edges[d])) < 2 for d in continuous):
            raise ValueError('Insufficient distinct independent bin limits for YODA')
        # Compute the final bin assignments once, after every refinement.
        # Masking and filling must use exactly the same local bin indices.
        rtn = self.get_estimate_cls()(*edges)
        indices = []
        bins = {}
        for dim, points in enumerate(positions):
            axis = yoda.Axis(edges[dim])
            if dim in continuous:
                vals = self.independent_variable_map[dim]['values']
                local = _continuous_indices(edges[dim], points, vals, rows, bool(checked_dims), axis)
                bins[dim] = axis.numBins()
            else:
                local = [axis.index(x) for x in points]
            indices.append(local)

        if checked_dims:
            self._separate_rounded_flows(indices, positions, edges, rows, continuous)
        for dim, count in bins.items():
            visible = set(indices[dim])
            for idx in range(1, count + 1):
                if idx not in visible:
                    rtn.maskSlice(dim, idx)

        first_row = {}
        for i, cell in enumerate(zip(*indices)):
            idx = rtn.localToGlobalIndex(*cell)
            if idx in first_row:
                self.omitted_rows.append((rows[i] + 1, rows[first_row[idx]] + 1))
                continue
            first_row[idx] = i
            y = abs(self.yval[i]) if math.isnan(self.yval[i]) else self.yval[i]
            rtn.bin(idx).setVal(y)
            self._set_error_breakdown(i, rtn.bin(idx))
        return rtn

    def warn_if_omitted(self, table_name, identifier):
        if not self.omitted_rows:
            return
        pairs = ', '.join(f'{row} -> {first}' for row, first in self.omitted_rows)
        count = len(self.omitted_rows)
        log.warning('YODA2 omitted %d input %s in %s (series %d, %s). '
                    'Rows sharing a bin (1-based, omitted -> kept) [%s]. '
                    'Check for overlapping intervals or coincident coordinates and export conflicting rows separately.',
                    count, 'row' if count == 1 else 'rows', table_name,
                    self.dependent_variable_index + 1, identifier, pairs)

    def create_objects(self):
        self.calculate_total_errors()

        estimate = self._create_estimate()

        return [estimate]


class Estimate0DYodaClass(EstimateYodaClass):
    dim = 0


class Estimate1DYodaClass(EstimateYodaClass):
    dim = 1


class Estimate2DYodaClass(EstimateYodaClass):
    dim = 2


class Estimate3DYodaClass(EstimateYodaClass):
    dim = 3


class YODA(ArrayWriter):
    help = 'Writes YODA output for table specified by --table parameter, the output should be defined as ' \
           'filepath to output yoda file'

    class_list = [Estimate3DYodaClass, Estimate2DYodaClass, Estimate1DYodaClass, Estimate0DYodaClass]

    @classmethod
    def options(cls):
        options = ArrayWriter.options()
        options['rivet_analysis_name'] = Option('rivet-analysis-name', 'r', type=str, default='RIVET_ANALYSIS_NAME',
                                                required=False, variable_mapping='rivet_analysis_name',
                                                help='Rivet analysis name, e.g. "ATLAS_2016_I1424838"')
        options['rivet_ref_match'] = Option('rivet-ref-match', 'm', type=str, default=None,
                                            required = False, variable_mapping='rivet_ref_match',
                                            help='Regex to match/select HepData identifiers')
        options['rivet_ref_unmatch'] = Option('rivet-ref-unmatch', 'u', type=str, default=None,
                                              required = False, variable_mapping='rivet_ref_unmatch',
                                              help='Regex to unmatch/deselect HepData identifiers')
        options['yoda_split_overlaps'] = Option(
            'yoda-split-overlaps', type=bool, default=False, required=False,
            variable_mapping='yoda_split_overlaps',
            help='Export each additional measurement sharing a bin under a separate -rowN path')
        options['yoda_keep_qualifiers'] = Option('yoda-keep-qualifiers', 'q', type=bool, default=False,
                                                  required = False, variable_mapping='yoda_keep_qualifiers',
                                                  help='Toggle to keep metadata qualifiers as annotations')
        return options

    def __init__(self, *args, **kwargs):
        super(YODA, self).__init__(*args, **kwargs)
        self.extension = 'yoda'
        self.write_func = yoda.core.writeYODA

    @staticmethod
    def _split_series(wrapper):
        """Keep disjoint intervals together. Give each other row its own grid."""
        axes = wrapper.independent_variable_map
        variable = wrapper.dependent_variable
        extra = set()
        lone_flow = False
        if len(axes) == 1:
            bins = axes[0]['values']
            active = [i for i, keep in enumerate(wrapper.is_number_var(variable)) if keep]
            if len(active) == 1:
                interval = bins[active[0]]
                lone_flow = interval.get('low') == -math.inf or interval.get('high') == math.inf
            if all(isinstance(bins[i].get(key), (float, int))
                   for i in active for key in ('low', 'high')):
                # Earliest finish retains the most non-overlapping components.
                # Prefer the inner interval when two upper limits coincide.
                intervals = sorted(active, key=lambda i: (bins[i]['high'], -bins[i]['low']))
                end = -math.inf
                underflow = None
                for i in intervals:
                    low, high = bins[i]['low'], bins[i]['high']
                    # Opposite flows with a shared threshold leave no
                    # finite bin between them. Use separate paths.
                    if low < end or (high == math.inf and low == underflow):
                        extra.add(i)
                    else:
                        end = high
                        if low == -math.inf:
                            underflow = high
        if not extra and not lone_flow:
            estimate, = wrapper.create_objects()
            if not wrapper.omitted_rows:
                return [('', estimate)] if estimate is not None else []
            extra = {row - 1 for row, _ in wrapper.omitted_rows}

        def subset(rows):
            # Preserve full axis context for flows and categorical coordinates.
            values = [v if i in rows else {'value': ''} for i, v in enumerate(variable['values'])]
            selected_axes = axes
            if len(axes) == 1 and len(rows) == 1:
                i, = rows
                interval = axes[0]['values'][i]
                low, high = interval.get('low'), interval.get('high')
                if low == -math.inf or high == math.inf:
                    # A standalone flow needs a masked finite bin on
                    # the other side. The extra edge carries no data.
                    edge = high if low == -math.inf else low
                    step = max(1., abs(edge) / 2)
                    outer = edge + step if low == -math.inf else edge - step
                    if not math.isfinite(outer):
                        raise ValueError('No finite companion edge for YODA flow')
                    selected_axes = [dict(axes[0], values=[interval, {'low': min(edge, outer),
                                                                     'high': max(edge, outer)}])]
                    values = [values[i], {'value': ''}]
            part = type(wrapper)(selected_axes, dict(variable, values=values), wrapper.dependent_variable_index)
            obj, = part.create_objects()
            if obj is None or part.omitted_rows:
                raise ValueError('Unable to separate overlapping YODA measurements')
            return obj

        retained = {i for i, keep in enumerate(wrapper.is_number_var(variable)) if keep} - extra
        return [('', subset(retained))] + [
            (f'-row{i + 1}', subset({i})) for i in sorted(extra)]

    def _write_table(self, table):
        table_num = str(table.index)
        table_ident = 'd' + table_num.zfill(2)
        res = _pattern_check(table_ident, self.rivet_ref_match, self.rivet_ref_unmatch)

        if not res:
            return []

        # Keep HDF5 labels intact. YODA 2.1.1 can fail to read numeric
        # bins with multiple error sources from its own HDF5 output.
        if self.extension == 'yoda':
            original = table
            table = self._prepare_plot_table(table, 'yoda')
            # Both error bounds and flow thresholds can add edges that
            # coincide with an existing one at the reader's precision.
            if any('errors' in v or v.get('low') == -math.inf or v.get('high') == math.inf
                   for axis in table.independent_variables for v in axis['values']):
                if table is original:
                    table = deepcopy(table)
                for i, axis in enumerate(table.independent_variables):
                    source = original.independent_variables[i]
                    if any('low' in new and 'low' not in old for new, old in zip(axis['values'], source['values'])):
                        table.independent_variables[i] = _RangeAxis(axis, source)
                    elif all(isinstance(v.get(k), (int, float))
                             for v in axis['values'] for k in ('low', 'high')):
                        ObjectWrapper.is_number_var(axis)
                        table.independent_variables[i] = _ExplicitAxis(axis)
        estimates = []
        if self.hepdata_doi:
            table_doi = 'doi:' + self.hepdata_doi + '/t' + table_num
        else:
            table_doi = ('"'+table.name+'"').encode('unicode_escape')
        # Keep the wrapper until the final Rivet identifier is known.
        axes = table.independent_variables
        for idep, variable in enumerate(table.dependent_variables):
            cls = next((c for c in self.class_list if c.match(axes, variable)), None)
            if cls is None:
                continue
            wrapper = cls(axes, variable, idep)
            rivet_identifier = table_ident + '-x01-y' + str(idep + 1).zfill(2)
            qualifiers = {}
            for qualifier in variable.get('qualifiers', []):
                if qualifier['name'] == 'Custom Rivet identifier':
                    rivet_identifier = qualifier['value']
                elif self.yoda_keep_qualifiers:
                    units = ' [%s]' % qualifier['units'] if 'units' in qualifier else ''
                    qualifiers[qualifier['name'] + units] = qualifier['value']

            if self.yoda_split_overlaps:
                series = self._split_series(wrapper)
            else:
                estimate, = wrapper.create_objects()
                if estimate is None:
                    continue
                wrapper.warn_if_omitted(table.name, rivet_identifier)
                series = [('', estimate)]

            for suffix, obj in series:
                identifier = rivet_identifier + suffix
                for key, value in qualifiers.items():
                    obj.setAnnotation(key, value)
                obj.setTitle(table_doi)
                obj.setPath('/REF/' + self.rivet_analysis_name + '/' + identifier)
                obj.setAnnotation('IsRef', '1')
                estimates.append(obj)
        return estimates

    def write(self, data_in, data_out, *args, **kwargs):
        """

        :param data_in:
        :type data_in: hepconverter.parsers.ParsedData
        :param data_out: filelike object
        :type data_out: file
        :param args:
        :param kwargs:
        """
        self._get_tables(data_in)

        estimates = []
        for i in range(len(self.tables)):
            table = self.tables[i]

            estimates += self._write_table(table)
        if self.yoda_split_overlaps:
            paths = set()
            for obj in estimates:
                if any(c.isspace() for c in obj.path()):
                    raise ValueError('Whitespace in YODA path: ' + obj.path())
                if obj.path() in paths:
                    raise ValueError('Duplicate YODA path: ' + obj.path())
                paths.add(obj.path())
        self.write_func(estimates, data_out)

class YODAH5(YODA):
    help = 'Writes YODA HDF5 output for table specified by --table parameter, the output should be defined as ' \
           'filepath to output yoda file and must end in .h5'

    def __init__(self, *args, **kwargs):
        super(YODAH5, self).__init__(*args, **kwargs)
        self.extension = 'yoda.h5'
        self.write_func = yoda.core.writeH5
