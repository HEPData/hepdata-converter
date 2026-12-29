# -*- encoding: utf-8 -*-
import json
import math
import os
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import yoda
import hepdata_converter
from hepdata_converter.parsers import ParsedData, Table
from hepdata_converter.testsuite import insert_data_as_file, insert_path, insert_paths
from hepdata_converter.testsuite.test_writer import WriterTestSuite
from hepdata_converter.writers import Writer

__author__ = 'Michał Szostak, Martin Habedank'


class YODAWriterTestSuite(WriterTestSuite):
    def _explicit_estimates(self, axes, *series, writer='yoda'):
        table = Table(index=1, data={
            'independent_variables': [{'header': {'name': f'X{i}'}, 'values': axis}
                                      for i, axis in enumerate(axes)],
            'dependent_variables': [{'header': {'name': f'Y{i}'}, 'values': [{'value': v} for v in ys]}
                                    for i, ys in enumerate(series)]})
        original = deepcopy(table.data)
        suffix = '.yoda' if writer == 'yoda' else '.yoda.h5'
        output = os.path.join(self.current_tmp, 'explicit' + suffix)
        Writer.get_concrete_class(writer)().write(ParsedData({}, [table]), output)
        self.assertEqual(table.data, original)
        # Inspect edge uniqueness before invoking the native reader.
        if writer == 'yoda':
            with open(output) as serialized:
                for line in serialized:
                    if line.startswith('Edges('):
                        edges = json.loads(line.split(': ', 1)[1])
                        self.assertEqual(len(edges), len(set(edges)))
        estimates = self._read_yoda(output)
        return [estimates[key] for key in sorted(estimates)]

    @staticmethod
    def _shared_envelope():
        return [{'low': 0, 'high': 10, 'value': 5, 'errors': [{'asymerror': {'minus': -5, 'plus': 25}}]},
                {'low': 20, 'high': 30, 'value': 25, 'errors': [{'asymerror': {'minus': -25, 'plus': 5}}]}]

    def test_explicit_limits_separate_shared_error_envelope(self):
        axis = self._shared_envelope()
        pair, = self._explicit_estimates([axis], [10, 20])
        self.assertEqual([pair.binAt(x).val() for x in (5., 25.)], [10, 20])
        self.assertEqual(list(pair.xEdges()), [0, 10, 20, 30])
        self.assertEqual(list(pair.maskedBins()), [2])

    def test_explicit_limits_respect_each_series_mask(self):
        axis = self._shared_envelope()
        axis.insert(1, {'low': 10, 'high': 20})
        full, sparse = self._explicit_estimates([axis], [10, 20, 30], [310, '-', 330])
        self.assertEqual([full.binAt(x).val() for x in (5., 15., 25.)], [10, 20, 30])
        self.assertEqual([sparse.binAt(x).val() for x in (5., 25.)], [310, 330])
        self.assertEqual(list(sparse.maskedBins()), [2])

    def test_explicit_limits_only_split_colliding_cells(self):
        axis = self._shared_envelope()
        for sibling in (['A', 'A'], ['A', 'B']):
            with self.subTest(sibling=sibling):
                estimate, = self._explicit_estimates([[{'value': v} for v in sibling], axis], [10, 20])
                self.assertEqual([estimate.binAt(k, x).val() for k, x in zip(sibling, (5., 25.))], [10, 20])
                self.assertEqual(list(estimate.yEdges()), [0, 10, 20, 30] if sibling[0] == sibling[1] else [0, 30])

    def test_explicit_limits_with_converted_siblings(self):
        axis = self._shared_envelope()
        sibling = [{'value': value} for value in ('0-1', '0-1', '1-2', '1-2')]
        for order in (0, 1):
            with self.subTest(order=order):
                axes = [axis * 2, sibling][::1 - 2 * order]
                estimate, = self._explicit_estimates(axes, [10, 20, 30, 40])
                values = [estimate.binAt(*point[::1 - 2 * order]).val()
                          for point in ((5., .5), (25., .5), (5., 1.5), (25., 1.5))]
                self.assertEqual(values, [10, 20, 30, 40])

    def test_explicit_limits_at_text_precision(self):
        axis = self._shared_envelope()
        for entry in axis:
            entry['errors'][0]['asymerror']['plus'] = 25.000001 - entry['value']
        estimate, = self._explicit_estimates([axis], [10, 20])
        self.assertEqual([estimate.binAt(x).val() for x in (5., 25.)], [10, 20])
        self.assertEqual(list(estimate.maskedBins()), [2, 3])

    def test_explicit_limits_plain_sibling_boundary(self):
        x = [{'low': 0, 'high': 10, 'value': 5, 'errors': [{'symerror': 5}]}] * 2
        for edge in (1.0000004, 1.0000006):
            y = [{'low': 0, 'high': edge, 'value': 1.}, {'low': edge, 'high': 2, 'value': 1.5}]
            for step in (1, -1):
                with self.subTest(edge=edge, step=step):
                    obj, = self._explicit_estimates([x, y][::step], [11, 22])
                    self.assertEqual([obj.binAt(*point[::step]).val()
                                      for point in [(5., .5), (5., 1.5)]], [11, 22])

    def test_explicit_limits_keep_plain_bins_next_to_a_flow_axis(self):
        # Recovering the second lower edge from its midpoint rounds it
        # down by one text step and masks part of the first measurement.
        edge = 2.0000015
        group = [{'low': 0., 'high': 1.}, {'low': 1., 'high': math.inf}]
        for end in (11., 10.):
            axis = [{'low': 2., 'high': edge}, {'low': edge, 'high': end}]
            for step in (1, -1):
                for order in (1, -1):
                    for writer in ('yoda', 'yodah5'):
                        with self.subTest(end=end, step=step, order=order, writer=writer):
                            axes = [a[::step] for a in (axis, group)[::order]]
                            obj, = self._explicit_estimates(axes, [11, 22][::step], writer=writer)
                            probes = [(2.00000075, .5), (2.00000125, .5), ((edge+end)/2, 1.5)]
                            self.assertEqual([obj.binAt(*p[::order]).val() for p in probes], [11, 11, 22])

    def test_explicit_limits_share_decimal_error_endpoints(self):
        # In decimal, 6.50000075 - 4.49999925 is the declared limit.
        # In binary it is one step below, on the other side of a text cut.
        edge = 2.0000015
        width = 4.49999925
        for sign in (1, -1):
            for errors in ([], [{'symerror': width}],
                           [{'asymerror': {'minus': -width, 'plus': width}}],
                           [{'symerror': width-1.e-9}], [{'symerror': width+1.e-9}]):
                axis = [{'low': min(sign*a, sign*b), 'high': max(sign*a, sign*b)}
                        for a, b in ((2., edge), (edge, 11.))]
                axis[1]['errors'] = errors
                if errors:
                    axis[1]['value'] = sign*6.50000075
                for step in (1, -1):
                    with self.subTest(sign=sign, errors=errors, step=step):
                        obj, = self._explicit_estimates([axis[::step]], [11, 22][::step])
                        self.assertEqual(obj.binAt(sign*6.50000075).val(), 22)
                        if errors and errors[0].get('symerror', width) > width:
                            self.assertIn(sign*2.000001, obj.xEdges())
                        else:
                            self.assertEqual(obj.binAt(sign*2.00000125).val(), 11)

    def test_explicit_limits_combine_errors_before_rounding(self):
        # Both 75% of 8.000006 and the two errors added in quadrature
        # reproduce the shared edge exactly for their respective centers.
        edge = 2.0000015
        for sign in (1, -1):
            for center, end, errors, shared in (
                    (8.000006, 14.0000105, [{'symerror': '75%'}], True),
                    (8.000006, 14.0000105, [{'asymerror': {'minus': '75%', 'plus': '-75%'}}], True),
                    (6.50000075, 11., [{'label': 'a', 'symerror': 1.583999736},
                                       {'label': 'b', 'symerror': 4.211999298}], True),
                    (6.50000075, 11., [{'label': 'a', 'symerror': 1.583999736},
                                       {'label': 'b', 'asymerror': {'minus': -4.211999298,
                                                                     'plus': 4.211999298}}], True),
                    (8.000006, 14.0000105, [{'symerror': '75.00000001%'}], False),
                    (6.50000075, 11., [{'label': 'a', 'symerror': 1.583999737},
                                       {'label': 'b', 'symerror': 4.211999298}], False)):
                axis = [{'low': min(sign*a, sign*b), 'high': max(sign*a, sign*b)}
                        for a, b in ((2., edge), (edge, end))]
                axis[1].update(value=sign*center, errors=errors)
                for step in (1, -1):
                    with self.subTest(sign=sign, errors=errors, step=step):
                        obj, = self._explicit_estimates([axis[::step]], [11, 22][::step])
                        self.assertEqual(obj.binAt(sign*center).val(), 22)
                        if shared:
                            self.assertEqual(obj.binAt(sign*2.00000125).val(), 11)
                            self.assertEqual(list(obj.maskedBins()), [])
                        else:
                            self.assertIn(sign*2.000001, obj.xEdges())

    def test_explicit_limits_distinguish_neighboring_component_widths(self):
        # The exact 3-4-5 pair places the lower endpoint at a text cut.
        # One binary64 step either way must put it on the correct side,
        # even when the floating-point sum gives the same total error.
        edge = 2.0000015
        for a in (2.6999995499999994, 2.69999955, 2.6999995500000002):
            for low in (edge, edge+1.e-8):
                for sign in (1, -1):
                    axis = [{'low': min(sign*l, sign*h), 'high': max(sign*l, sign*h)}
                            for l, h in ((2., edge), (low, 11.))]
                    axis[1].update(value=sign*6.50000075,
                                   errors=[{'label': 'a', 'symerror': a}, {'label': 'b', 'symerror': 3.5999994}])
                    for step in (1, -1):
                        with self.subTest(a=a, low=low, sign=sign, step=step):
                            obj, = self._explicit_estimates([axis[::step]], [11, 22][::step])
                            if a > 2.69999955:
                                self.assertIn(sign*2.000001, obj.xEdges())
                            else:
                                self.assertEqual(obj.binAt(sign*2.00000125).val(), 11)
                                self.assertEqual(list(obj.maskedBins()), [])

    def test_explicit_limits_keep_distinct_error_edges_for_range_labels(self):
        # An error extends past the next range. Both endpoints print
        # alike, so only the original range label preserves the distinction.
        for sign, label in ((1, '10 - 20'), (-1, '-20 - -10')):
            for width in (5., 5.0000001):
                lo, hi = sorted((0., sign*10.))
                axis = [{'low': lo, 'high': hi, 'value': sign*5., 'errors': [{'symerror': width}]},
                        {'value': label}]
                for step in (1, -1):
                    with self.subTest(sign=sign, width=width, step=step):
                        obj, = self._explicit_estimates([axis[::step]], [11, 22][::step])
                        if width == 5.:
                            self.assertEqual(obj.binAt(sign*15.).val(), 22)
                        else:
                            self.assertEqual(obj.binAt(label).val(), 22)

    def test_explicit_limits_keep_numeric_lookup_for_two_inferred_edges(self):
        # Neither upper error bound is the declared 4. They may share a
        # printed value without making the converted range ambiguous.
        for sign, label in ((1, '5-6'), (-1, '-6 - -5')):
            for width in (1.5000001, 1.5000006):
                axis = []
                for x, error in ((2.5, width), (3.5, .5000002)):
                    center = sign*x
                    axis.append({'low': center-.5, 'high': center+.5, 'value': center,
                                 'errors': [{'symerror': error}]})
                axis.append({'value': label})
                for step in (1, -1):
                    with self.subTest(sign=sign, width=width, step=step):
                        obj, = self._explicit_estimates([axis[::step]], [11, 22, 33][::step])
                        self.assertEqual([obj.binAt(sign*x).val() for x in (2.5, 3.5, 5.5)], [11, 22, 33])
                        self.assertEqual(sign*4.000001 in obj.xEdges(), width == 1.5000006)

    def test_explicit_limits_share_printed_errors_next_to_a_range(self):
        # The two uncertainty bounds print alike. Neither is a boundary
        # of the converted 4-5 range, which must still support numeric lookup.
        group = [{'low': i, 'high': i+1} for i in (0, 1, 0)]
        for delta in (5.e-10, 1.e-7):
            axis = [{'low': 1., 'high': 2.0000005005, 'value': 1.5,
                     'errors': [{'asymerror': {'minus': -.5, 'plus': .5000005-d}}]}
                    for d in (delta, 1.e-7)]
            axis.append({'value': '4-5'})
            for step in (1, -1):
                with self.subTest(delta=delta, step=step):
                    obj, = self._explicit_estimates([axis[::step], group[::step]], [11, 22, 33][::step])
                    probes = [(1.5, .5), (1.5, 1.5), (4.5, .5)]
                    self.assertEqual([obj.binAt(*p).val() for p in probes], [11, 22, 33])

    def test_explicit_limits_preserve_gaps_at_text_precision(self):
        # The first center is inside its declared bin, even if its upper
        # limit prints as 1. An error on a different row must not move it.
        for upper in (1.0000004, 1.0000006):
            for errors in ([], [{'asymerror': {'minus': -1., 'plus': upper - 1.}}]):
                left = {'low': 0., 'high': upper, 'value': 1.}
                if errors:
                    left['errors'] = errors
                right = {'low': 2., 'high': 3., 'value': 2.5, 'errors': [{'symerror': .5}]}
                for step in (1, -1):
                    with self.subTest(upper=upper, errors=errors, step=step):
                        obj, = self._explicit_estimates([[left, right][::step]], [11, 22][::step])
                        self.assertEqual(list(obj.maskedBins()), [2])
                        self.assertEqual([obj.binAt(x).val() for x in (.5, 2.5)], [11, 22])

    def test_explicit_limits_preserve_reconstructed_and_split_gaps(self):
        # Symmetric and asymmetric errors reconstruct the declared upper
        # edge one floating-point step away. The last case adds it by
        # splitting a common error envelope.
        cases = [
            ([{'low': 9.999998, 'high': 10.000004, 'value': 10.000001, 'errors': [{'symerror': .000003}]},
              {'low': 10.00001, 'high': 10.00003}], (9.999999, 10.00002)),
            ([{'low': 1.199999, 'high': 1.2000002, 'value': 1.2,
               'errors': [{'asymerror': {'minus': -.000001, 'plus': .0000002}}]},
              {'low': 1.200002, 'high': 1.200004}], (1.1999995, 1.200003)),
            ([{'low': 0., 'high': 1.0000004, 'value': 1., 'errors': [{'asymerror': {'minus': -1., 'plus': 2.}}]},
              {'low': 2., 'high': 3., 'value': 2.5, 'errors': [{'asymerror': {'minus': -2.5, 'plus': .5}}]}],
             (.5, 2.5)),
        ]
        for axis, probes in cases:
            with self.subTest(axis=axis):
                obj, = self._explicit_estimates([axis], [11, 22])
                self.assertEqual(list(obj.maskedBins()), [2])
                self.assertEqual([obj.binAt(x).val() for x in probes], [11, 22])

    def test_explicit_limits_round_lower_bound_away_from_gap(self):
        axis = [{'low': -1., 'high': 0., 'value': -.5, 'errors': [{'symerror': .5}]},
                {'low': 1.0000006, 'high': 2., 'value': 1.0000008}]
        obj, = self._explicit_estimates([axis], [11, 22])
        self.assertEqual(list(obj.maskedBins()), [2])
        self.assertEqual([obj.binAt(x).val() for x in (-.5, 1.5)], [11, 22])

    def test_explicit_limits_keep_gap_when_other_bins_split(self):
        axis = [{'low': 0., 'high': 1.0000004, 'value': 1.},
                {'low': 10, 'high': 20, 'value': 15, 'errors': [{'asymerror': {'minus': -5, 'plus': 25}}]},
                {'low': 30, 'high': 40, 'value': 35, 'errors': [{'asymerror': {'minus': -25, 'plus': 5}}]}]
        obj, = self._explicit_estimates([axis], [11, 22, 33])
        self.assertEqual(list(obj.maskedBins()), [2, 4])
        self.assertEqual([obj.binAt(x).val() for x in (.5, 15., 35.)], [11, 22, 33])

    def test_explicit_limits_split_next_to_a_rounded_edge(self):
        # Adding the second bin's lower limit must not move the first
        # measurement across an existing edge with the same printed value.
        for low in (1.0000002, 1.0000004, 1.0000006):
            axis = [{'low': 0., 'high': 1.0000002, 'value': 1.},
                    {'low': low, 'high': 2., 'value': 1.5, 'errors': [{'symerror': 1.5}]},
                    {'low': 2., 'high': 3., 'value': 2.5, 'errors': [{'asymerror': {'minus': -2.5, 'plus': .5}}]}]
            for step in (1, -1):
                with self.subTest(low=low, step=step):
                    obj, = self._explicit_estimates([axis[::step]], [11, 22, 33][::step])
                    self.assertEqual([obj.binAt(x).val() for x in (.5, 1.5, 2.5)], [11, 22, 33])
                    self.assertEqual(list(obj.maskedBins()), [2] if low == 1.0000006 else [])

    def test_explicit_limits_use_new_separators_at_text_precision(self):
        # The first group needs a separator. A different group's midpoint
        # falls between that separator and the edge a text reader sees.
        k = 2000000.
        group = [{'low': i, 'high': i+1} for i in (0, 0, 1)]
        for sign in (-1, 1):
            # The last error edge can either add a new rounded limit or
            # coincide with the existing high edge of its interval.
            for split, plus3 in ((-1.125, .6875), (-1., .6875), (-1.125, .8125)):
                bounds = [(-2.625, split), (split, .875), (-1.875, -.25)]
                axis = [{'low': min(sign*(k+a), sign*(k+b)), 'high': max(sign*(k+a), sign*(k+b))}
                        for a, b in bounds]
                centers = [-1.875, -.125, -1.0625]
                for entry, x, (minus, plus) in zip(axis, centers, [(-.75, .25), (-.25, 1.), (-.5625, plus3)]):
                    errors = (sign*minus, sign*plus)
                    entry.update(value=sign*(k+x), errors=[{'asymerror': {'minus': min(errors), 'plus': max(errors)}}])
                for step in (1, -1):
                    for writer in ('yoda', 'yodah5'):
                        with self.subTest(sign=sign, split=split, plus3=plus3, step=step, writer=writer):
                            axes = [axis[::step], group[::step]]
                            series = [[11, v, 33][::step] for v in (22, '-')]
                            full, masked = self._explicit_estimates(axes, *series, writer=writer)
                            for obj in (full, masked):
                                self.assertEqual(obj.binAt(sign*(k+centers[2]), 1.5).val(), 33)
                            self.assertEqual([full.binAt(sign*(k+x), .5).val() for x in centers[:2]], [11, 22])
                            if writer == 'yoda':
                                self.assertIn(sign*(k-1), full.xEdges())
                                self.assertTrue(math.isnan(full.binAt(sign*(k-.5), 1.5).val()))

    @staticmethod
    def _rounded_interval(sign, low, high, left=None, right=None):
        # Text edges near 2e6 have unit spacing. All offsets are binary fractions.
        k = 2000000.
        bounds = (sign*(k+low), sign*(k+high))
        x = sign*(k+(low+high)*.5)
        point = {'low': min(bounds), 'high': max(bounds), 'value': x}
        if left is not None:
            errors = (sign*(k+left)-x, sign*(k+right)-x)
            point['errors'] = [{'asymerror': {'minus': min(errors), 'plus': max(errors)}}]
        return point

    def test_explicit_limits_separate_disjoint_rectangles(self):
        # The first two rows are disjoint in X. The third is separated
        # from both in Y. Neither axis alone has disjoint projections.
        for sign in (-1, 1):
            left = self._rounded_interval(sign, -2.625, -1.125, -2.625, -1.625)
            right = self._rounded_interval(sign, -1.125, .875, -.375, .875)
            middle = self._rounded_interval(sign, -1.625, -.375)
            other = self._rounded_interval(sign, -2.75, -1.125, -2.75, -1.625)
            for aligned in (False, True):
                second = self._rounded_interval(sign, -1.125, .875) if aligned else right
                axes = [[left, second, middle], [left, other, right]]
                for step in (1, -1):
                    for writer in ('yoda', 'yodah5'):
                        with self.subTest(sign=sign, aligned=aligned, step=step, writer=writer):
                            selected = [column[::step] for column in axes[::step]]
                            series = [[11, 22, 33][::step], [11, '-', 33][::step]]
                            full, sparse = self._explicit_estimates(selected, *series, writer=writer)
                            points = [(x['value'], y['value']) for x, y in zip(*selected)]
                            self.assertEqual([full.binAt(*p).val() for p in points], series[0])
                            self.assertEqual([sparse.binAt(*p).val() for p in points[::2]], series[0][::2])
                            self.assertEqual(sorted(b.val() for b in full.bins() if math.isfinite(b.val())),
                                             [11, 22, 33])

    def test_explicit_limits_keep_finite_centers_in_regular_bins(self):
        # A shared raw error bound can print inside another group's
        # interval. A measurement there must not become a flow value.
        groups = [{'low': i, 'high': i+1} for i in range(2)]
        for sign in (-1, 1):
            for edge in (.375, 2.):
                axis = [self._rounded_interval(sign, -1.75, 2., -1.75, edge),
                        self._rounded_interval(sign, -1.75, .375)]
                for step in (1, -1):
                    for writer in ('yoda', 'yodah5'):
                        with self.subTest(sign=sign, edge=edge, step=step, writer=writer):
                            axes = [axis[::step], groups[::step]]
                            full, alone = self._explicit_estimates(axes, [11, 22][::step], [11, '-'][::step],
                                                                   writer=writer)
                            for obj in (full, alone):
                                self.assertEqual(obj.binAt(axis[0]['value'], .5).val(), 11)
                                self.assertTrue(math.isnan(obj.binAt(sign*2000010., .5).val()))
                            self.assertEqual(full.binAt(axis[1]['value'], 1.5).val(), 22)
                            self.assertEqual(sorted(b.val() for b in full.bins() if math.isfinite(b.val())), [11, 22])

    def test_explicit_limits_share_a_printed_separator_across_groups(self):
        # The two cuts differ before serialization. Keeping either raw
        # cut would put both centers of the other group on the same side.
        groups = [{'value': v} for v in 'aabb']
        for sign in (-1, 1):
            for cuts in ((-1.375, -.625), (-1., -1.)):
                axis = [self._rounded_interval(sign, lo, hi, -1.625, -.375)
                        for cut in cuts for lo, hi in ((-1.625, cut), (cut, -.375))]
                for step in (1, -1):
                    with self.subTest(sign=sign, cuts=cuts, step=step):
                        full, sparse = self._explicit_estimates([axis[::step], groups[::step]],
                                                               [11, 22, 33, 44][::step], [11, 22, '-', '-'][::step])
                        for obj, values in ((sparse, [11, 22]), (full, [11, 22, 33, 44])):
                            self.assertIsNotNone(obj.xEdges())
                            self.assertEqual(list(obj.xEdges()), sorted(sign*x for x in (1999998., 1999999., 2000000.)))
                            for x, g, expected in zip(axis, groups, values):
                                self.assertEqual(obj.binAt(x['value'], g['value']).val(), expected)

    def test_explicit_limits_unprintable_sibling_bin(self):
        x = [{'low': 0, 'high': 10, 'value': 5, 'errors': [{'symerror': 5}]}] * 2
        y = [{'low': 1.0000001, 'high': 1.0000002, 'value': 1.00000015},
             {'low': 1.0000002, 'high': 2., 'value': 1.5}]
        obj, = self._explicit_estimates([x, y], [11, 22])
        for point, expected in zip(y, (11, 22)):
            key = "{value} ({low} - {high})".format(**point)
            self.assertEqual(obj.binAt(5., key).val(), expected)

    def test_explicit_limits_round_before_masking(self):
        for error in (.2, .19):
            for other in ({'value': '0.25-0.35'}, {'low': .25, 'high': .35}):
                with self.subTest(error=error, other=other):
                    axis = [{'low': 0, 'high': .2, 'value': .1, 'errors': [{'symerror': error}]}, other]
                    obj, = self._explicit_estimates([axis], [11, 22])
                    self.assertEqual([obj.binAt(x).val() for x in (.1, .3)], [11, 22])

    def test_explicit_limits_honor_flow_thresholds(self):
        for error in (5, 6):
            with self.subTest(error=error):
                axis = [{'low': float('-inf'), 'high': 0},
                        {'low': 0, 'high': 10, 'value': 5, 'errors': [{'symerror': error}]},
                        {'low': 10, 'high': float('inf')}]
                obj, = self._explicit_estimates([axis], [11, 22, 33])
                self.assertEqual(list(obj.xEdges()), [0, 10])
                self.assertEqual([obj.binAt(x).val() for x in (-.1, 5., 10., 100.)], [11, 22, 33, 33])

    def test_explicit_limits_nested_flow_and_sibling(self):
        axis = self._shared_envelope()
        for entry in axis:
            entry['errors'][0]['asymerror']['plus'] = 40 - entry['value']
        axis.append({'low': 30, 'high': float('inf')})
        obj, = self._explicit_estimates([axis], [11, 22, 33])
        self.assertEqual([obj.binAt(x).val() for x in (5., 25., 30., 100.)], [11, 22, 33, 33])
        sibling = [{'low': 0, 'high': 10, 'value': 5, 'errors': [{'symerror': 6}]},
                   {'low': 10, 'high': float('inf')}]
        mixed, = self._explicit_estimates([sibling, axis[:2]], [11, 22])
        self.assertEqual(mixed.binAt(5., 5.).val(), 11)
        self.assertEqual(mixed.binAt(100., 25.).val(), 22)

    def test_explicit_limits_only_flow_active(self):
        axis = [{'low': float('-inf'), 'high': 0}] + self._shared_envelope()
        axis.append({'low': 30, 'high': float('inf')})
        both, lower, upper = self._explicit_estimates(
            [axis], [11, '-', '-', 44], [12, '-', '-', '-'], ['-', '-', '-', 45])
        self.assertEqual([both.binAt(x).val() for x in (-1., 31.)], [11, 44])
        self.assertEqual(lower.binAt(-1.).val(), 12)
        self.assertEqual(upper.binAt(31.).val(), 45)
        for obj in (both, lower, upper):
            self.assertEqual(list(obj.xEdges()), [0, 30])
            self.assertEqual(list(obj.maskedBins()), [1])

    def test_explicit_limits_reject_nonfinite_center(self):
        axis = self._shared_envelope()
        axis.append({'low': 30, 'high': 40, 'value': float('nan'), 'errors': [{'symerror': 1}]})
        with self.assertRaisesRegex(ValueError, 'non-finite'):
            self._explicit_estimates([axis], [11, 22, 33])
        obj, = self._explicit_estimates([axis], [11, 22, '-'])
        self.assertEqual([obj.binAt(x).val() for x in (5., 25.)], [11, 22])

    def test_explicit_limits_unprintable_boundary(self):
        # No boundary at YODA text precision can separate these centers.
        boundary = 10.0000005
        centers = (10.00000025, 10.00000075)
        axis = [{'low': lo, 'high': hi, 'value': x,
                 'errors': [{'asymerror': {'minus': -x, 'plus': 20 - x}}]}
                for lo, hi, x in zip((0, boundary), (boundary, 20), centers)]
        estimate, = self._explicit_estimates([axis], [10, 20])
        self.assertEqual([b.val() for b in estimate.bins()], [10, 20])
        for row, expected in zip(axis, (10, 20)):
            key = "{value} ({low} - {high})".format(**row)
            self.assertEqual(estimate.binAt(key).val(), expected)
        sibling = [{'value': v} for v in ('A', 'B')]
        mixed, = self._explicit_estimates([axis, sibling], [10, 20])
        self.assertEqual(list(mixed.xEdges()), [0, 20])
        self.assertEqual([mixed.binAt(x, k).val() for x, k in zip(centers, 'AB')], [10, 20])

    def test_explicit_limits_with_flow_and_mask(self):
        left, right = self._shared_envelope()
        sibling = [{'low': 0, 'high': 1}] * 2 + [{'low': 1, 'high': float('inf')}]
        full, sparse = self._explicit_estimates([[left, right, left], sibling], [10, 20, 30], ['40', '50', '-'])
        self.assertEqual([full.binAt(x, .5).val() for x in (5., 25.)], [10, 20])
        self.assertEqual(full.binAt(5., 1.5).val(), 30)
        self.assertEqual([sparse.binAt(x, .5).val() for x in (5., 25.)], [40, 50])

    def test_explicit_limits_use_active_declared_bounds(self):
        axis = self._shared_envelope()
        axis[0]['low'] = 1e-8
        axis.append({'low': 30, 'high': float('inf')})
        estimate, = self._explicit_estimates([axis], ['10', '20', '-'])
        self.assertEqual([estimate.binAt(x).val() for x in (5., 25.)], [10, 20])

    def test_explicit_limits_coalesce_printed_edges(self):
        axis = [{'low': 0, 'high': 10, 'value': 5, 'errors': [{'symerror': 5.0000001}]},
                {'low': 10, 'high': 20}]
        estimate, = self._explicit_estimates([axis], [10, 20])
        self.assertEqual([estimate.binAt(x).val() for x in (5., 15.)], [10, 20])
        self.assertEqual(list(estimate.maskedBins()), [])

    def test_explicit_limits_use_unmasked_flow_row(self):
        axis = self._shared_envelope()
        extra = [{'low': 10, 'high': 20}, {'low': 30, 'high': float('inf')}]
        # The overflow must be found from the correct row after masking.
        estimate, = self._explicit_estimates([axis + extra], [10, 20, '-', 40])
        self.assertEqual([estimate.binAt(x).val() for x in (5., 25., 41.)], [10, 20, 40])

    def test_explicit_limits_reject_nonfinite_error(self):
        axis = self._shared_envelope()
        axis[0]['errors'] = [{'symerror': float('nan')}]
        with self.assertRaisesRegex(ValueError, 'non-finite'):
            self._explicit_estimates([axis], [10, 20])

    def test_explicit_limits_keep_repeated_and_overlapping_bins(self):
        for low in (0, 10):
            with self.subTest(low=low):
                left, right = self._shared_envelope()
                left['high'] = 30
                right['low'] = low
                estimate, = self._explicit_estimates([[left, right]], [10, 20])
                self.assertEqual(list(estimate.xEdges()), [0, 30])
                self.assertEqual(estimate.binAt(5.).val(), 10)

    def _read_yoda(self, path):
        # YODA 2.1.1 can leave the calling thread in the C locale, breaking
        # subsequent tests that open UTF-8 submissions.
        with ThreadPoolExecutor(max_workers=1) as reader:
            return reader.submit(yoda.read, path).result()

    @insert_path('yaml/ins1413748')
    def test_inclusive_bin_omission(self, submission):
        path = os.path.join(self.current_tmp, 'inclusive.yoda')
        with self.assertLogs(Writer.get_concrete_class('yoda').__module__, level='WARNING') as logs:
            hepdata_converter.convert(submission, path, options={'output_format': 'yoda', 'table': 'Table 17'})
        message, = logs.output
        self.assertIn('Table 17', message)
        self.assertIn('d17-x01-y01', message)
        self.assertIn('4 -> 3', message)
        estimate, = self._read_yoda(path).values()
        self.assertEqual([b.val() for b in estimate.bins()], [-0.0475, 0.1082, 0.2834])
        self.assertEqual(estimate.binAt(4999.5).val(), 0.2834)

    @insert_path('yaml/ins1413748')
    def test_split_inclusive_measurement(self, submission):
        path = os.path.join(self.current_tmp, 'split.yoda')
        hepdata_converter.convert(submission, path, options={
            'output_format': 'yoda', 'table': 'Table 17', 'yoda_split_overlaps': True})
        estimates = self._read_yoda(path)
        base = '/REF/RIVET_ANALYSIS_NAME/d17-x01-y01'
        self.assertEqual(set(estimates), {base, base + '-row4'})
        self.assertEqual([b.val() for b in estimates[base].bins()], [-0.0475, 0.1082, 0.2834])
        cell, = estimates[base + '-row4'].bins()
        self.assertEqual((cell.xMin(), cell.xMax(), cell.val()), (0., 9999., 0.0955))
        self.assertAlmostEqual(cell.errAvg('stat'), 0.0059)
        self.assertAlmostEqual(cell.errAvg('sys'), 0.0071)

    def test_split_respects_series_and_custom_identifiers(self):
        path = os.path.join(self.current_tmp, 'collisions.yoda')
        axis = {'values': [{'low': 0, 'high': 1} for _ in range(4)]}
        def series(name, values):
            return {'qualifiers': [{'name': 'Custom Rivet identifier', 'value': name}],
                    'values': [{'value': v} for v in values]}
        columns = [series('signal', ['', 11, 22, 33]), series('control', [44, '', '', ''])]
        table = Table(index=1, data={'independent_variables': [axis], 'dependent_variables': columns})
        original = deepcopy(table.data)
        writer = Writer.get_concrete_class('yoda')(yoda_split_overlaps=True)
        writer.write(ParsedData({}, [table]), path)
        self.assertEqual(table.data, original)
        self.assertEqual({k.split('/')[-1]: obj.binAt(0.5).val()
                          for k, obj in self._read_yoda(path).items()},
                         {'signal': 11, 'signal-row3': 22, 'signal-row4': 33, 'control': 44})
        table.dependent_variables[1] = series('signal-row3', [44, '', '', ''])
        with self.assertRaisesRegex(ValueError, 'signal-row3'):
            writer.write(ParsedData({}, [table]), path)

        table.dependent_variables[1] = series('signal-row3 ', [44, '', '', ''])
        with self.assertRaisesRegex(ValueError, 'signal-row3'):
            writer.write(ParsedData({}, [table]), path)

    def test_split_interval_order_and_flow_context(self):
        for fmt, extension in [('yoda', '.yoda'), ('yodah5', '.yoda.h5')]:
            for bounds, separate in [([(0, 3), (0, 1), (1, 3)], 1),
                                     ([(0, 3), (1, 4)], 2),
                                     ([(0, 1), (1, math.inf), (1, math.inf)], 3)]:
                with self.subTest(fmt=fmt, bounds=bounds):
                    path = os.path.join(self.current_tmp, 'split' + extension)
                    table = Table(index=1, data={
                        'independent_variables': [{'values': [{'low': a, 'high': b} for a, b in bounds]}],
                        'dependent_variables': [{'values': [{'value': i + 1} for i in range(len(bounds))]}]})
                    Writer.get_concrete_class(fmt)(yoda_split_overlaps=True).write(ParsedData({}, [table]), path)
                    objects = self._read_yoda(path)
                    base = '/REF/RIVET_ANALYSIS_NAME/d01-x01-y01'
                    self.assertEqual(len(objects), 2)
                    for row, (low, high) in enumerate(bounds, 1):
                        obj = objects[base + (f'-row{row}' if row == separate else '')]
                        cell = obj.binAt(low + 0.5)
                        self.assertEqual(cell.val(), row)
                        if math.isfinite(high):
                            self.assertEqual((cell.xMin(), cell.xMax()), (low, high))

    def test_split_inclusive_and_opposite_flows(self):
        for fmt, ext in [('yoda', '.yoda'), ('yodah5', '.yoda.h5')]:
            for bounds, suffixes in [
                ([(5, math.inf)], ['']),
                ([(-math.inf, -5)], ['']),
                ([(0, 1), (1, 2), (0, math.inf)], ['', '', '-row3']),
                ([(0, 1), (1, 2), (-math.inf, 2)], ['', '', '-row3']),
                ([(-math.inf, 1), (1, math.inf), (0, 2)], ['', '-row2', '-row3']),
            ]:
                with self.subTest(fmt=fmt, bounds=bounds):
                    path = os.path.join(self.current_tmp, 'flows' + ext)
                    axis = {'values': [{'low': a, 'high': b} for a, b in bounds]}
                    ys = {'values': [{'value': value, 'errors': [{'label': 'stat', 'symerror': 1}]}
                                     for value in (10, 20, 30)[:len(bounds)]]}
                    table = Table(index=1, data={'independent_variables': [axis], 'dependent_variables': [ys]})
                    Writer.get_concrete_class(fmt)(yoda_split_overlaps=True).write(ParsedData({}, [table]), path)
                    objects = self._read_yoda(path)
                    self.assertEqual(len(objects), len(set(suffixes)))
                    for i, ((low, high), suffix) in enumerate(zip(bounds, suffixes), 1):
                        obj = objects['/REF/RIVET_ANALYSIS_NAME/d01-x01-y01' + suffix]
                        cell = obj.binAt(high - 0.5 if low == -math.inf else low + 0.5)
                        self.assertEqual((cell.xMin(), cell.xMax()), (low, high))
                        self.assertEqual((cell.val(), cell.errAvg('stat')), (10 * i, 1))

    def test_omissions_use_input_rows_per_series(self):
        # The first column has missing measurements. The second has two
        # collisions after a missing row, but the other grid slice is distinct.
        axes = [
            {'values': [{'value': v} for v in ('A', 'A', 'A', 'B', 'A')]},
            {'values': [{'low': 0, 'high': h} for h in (2, 2, 3, 3, 3.5)]}]
        columns = [
            {'values': [{'value': v} for v in (0, '', '', 5, '')]},
            {'values': [{'value': v} for v in ('', 10, 20, 30, 40)]}]
        table = Table(index=7, data={'independent_variables': axes, 'dependent_variables': columns})
        path = os.path.join(self.current_tmp, 'grid.yoda')
        with self.assertLogs(Writer.get_concrete_class('yoda').__module__, level='WARNING') as logs:
            Writer.get_concrete_class('yoda')().write(ParsedData({}, [table]), path)
        message, = logs.output
        self.assertIn('d07-x01-y02', message)
        self.assertIn('3 -> 2, 5 -> 2', message)
        first, second = sorted(self._read_yoda(path).values(), key=lambda obj: obj.path())
        self.assertEqual([first.binAt(key, 1.).val() for key in ('A', 'B')], [0, 5])
        self.assertEqual([second.binAt(key, 1.).val() for key in ('A', 'B')], [10, 30])

    @insert_path('yaml_full')
    @insert_data_as_file('yoda/full.yoda')
    def test_simple_parse(self, yaml_simple_path, yoda_template):
        output_file_path = os.path.join(self.current_tmp, 'datafile.yoda')
        hepdata_converter.convert(yaml_simple_path, output_file_path,
                                  options={'output_format': 'yoda',
                                           'validator_schema_version': '0.1.0',
                                           'hepdata_doi': '10.17182/hepdata.62535.v1',
                                           'yoda_keep_qualifiers' : True,
                                           'rivet_analysis_name': 'ATLAS_2012_I1203852'})

        self.assertNotEqual(os.stat(output_file_path).st_size, 0, 'output yoda file is empty')
        with open(output_file_path, 'r') as f:
            self.assertMultiLineAlmostEqual(f, yoda_template)

    @insert_paths('yaml/ins1283183', 'yaml/ins1397637', 'yaml/ins699647', 'yaml/ins1413748')
    def test_parse_all(self, test_submissions):

        for idx, test_submission in enumerate(test_submissions):
            output_file_path = os.path.join(self.current_tmp, 'data-{}.yoda'.format(idx))

            hepdata_converter.convert(test_submission, output_file_path,
                                      options={'output_format': 'yoda'})

            self.assertNotEqual(os.stat(output_file_path).st_size, 0, 'output yoda file is empty')

    @insert_path('yaml_full')
    @insert_data_as_file('yoda/full_match.yoda')
    def test_parse_pattern_match(self, yaml_simple_path, yoda_template):
        output_file_path = os.path.join(self.current_tmp, 'datafile.yoda')
        hepdata_converter.convert(yaml_simple_path, output_file_path,
                                  options={'output_format': 'yoda',
                                           'validator_schema_version': '0.1.0',
                                           'hepdata_doi': '10.17182/hepdata.62535.v1',
                                           'rivet_analysis_name': 'ATLAS_2012_I1203852',
                                           'yoda_keep_qualifiers' : True,
                                           'rivet_ref_match': 'd01'})

        self.assertNotEqual(os.stat(output_file_path).st_size, 0, 'output yoda file is empty')
        with open(output_file_path, 'r') as f:
            self.assertMultiLineAlmostEqual(f, yoda_template)

    @insert_path('yaml_full')
    @insert_data_as_file('yoda/full_unmatch.yoda')
    def test_parse_pattern_unmatch(self, yaml_simple_path, yoda_template):
        output_file_path = os.path.join(self.current_tmp, 'datafile.yoda')
        hepdata_converter.convert(yaml_simple_path, output_file_path,
                                  options={'output_format': 'yoda',
                                           'validator_schema_version': '0.1.0',
                                           'hepdata_doi': '10.17182/hepdata.62535.v1',
                                           'rivet_analysis_name': 'ATLAS_2012_I1203852',
                                           'yoda_keep_qualifiers' : True,
                                           'rivet_ref_unmatch': 'd07'})

        self.assertNotEqual(os.stat(output_file_path).st_size, 0, 'output yoda file is empty')
        with open(output_file_path, 'r') as f:
            self.assertMultiLineAlmostEqual(f, yoda_template)

    @insert_path('yaml_no_independent')
    @insert_data_as_file('yoda/no_independent.yoda')
    def test_parse_no_independent(self, yaml_simple_path, yoda_template):
        output_file_path = os.path.join(self.current_tmp, 'datafile.yoda')
        hepdata_converter.convert(yaml_simple_path, output_file_path,
                                  options={'output_format': 'yoda',
                                           'validator_schema_version': '0.1.0',
                                           'rivet_analysis_name': 'ATLAS_2021_I1887997'})

        self.assertNotEqual(os.stat(output_file_path).st_size, 0, 'output yoda file is empty')
        with open(output_file_path, 'r') as f:
            self.assertMultiLineAlmostEqual(f, yoda_template)

    def test_sparse_flows_do_not_fill_gaps(self):
        bins = [{'low': i, 'high': i + 1} for i in range(4)]
        bins.append({'low': 4, 'high': float('inf')})
        bins.append({'low': float('-inf'), 'high': 0})
        series = [[11, '-', '-', 44, 55, 66], [11, 22, 33, 44, 55, 66],
                  ['-', 22, 33, '-', 55, 66], [11, '-', '-', 44, '-', '-']]
        for writer in ('yoda', 'yodah5'):
            with self.subTest(writer=writer):
                sparse, full, middle, plain = self._explicit_estimates([bins], *series, writer=writer)
                for obj in (sparse, plain):
                    self.assertEqual(list(obj.vals()), [11, 44])
                    self.assertEqual(list(obj.maskedBins()), [2])
                    self.assertTrue(math.isnan(obj.binAt(2.5).val()))
                self.assertEqual(list(full.vals()), [11, 22, 33, 44])
                self.assertEqual(list(middle.vals()), [22, 33])
                self.assertEqual(list(middle.maskedBins()), [1, 4])
                for obj in (sparse, full, middle):
                    self.assertEqual([obj.binAt(x).val() for x in (-.5, 4.5)], [66, 55])
                for x in (.5, 3.5):
                    self.assertTrue(math.isnan(middle.binAt(x).val()))

    def test_sparse_flows_keep_one_decimal_threshold(self):
        # The midpoint minus its lower error is 0.10000000000000009.
        axis = [{'low': float('-inf'), 'high': .1}, {'low': .1, 'high': 4}]
        full, only_flow = self._explicit_estimates([axis], [11, 22], [11, '-'])
        for obj in (full, only_flow):
            self.assertEqual(list(obj.xEdges()), [.1, 4])
            self.assertEqual(obj.binAt(0.).val(), 11)
        self.assertEqual(list(full.vals()), [22])
        self.assertEqual(list(only_flow.maskedBins()), [1])

    def test_sparse_flows_with_finite_centers(self):
        axis = [{'low': float('-inf'), 'high': 0, 'value': -1},
                {'low': 0, 'high': 4},
                {'low': 4, 'high': float('inf'), 'value': 5}]
        for writer in ('yoda', 'yodah5'):
            with self.subTest(writer=writer):
                obj, = self._explicit_estimates([axis], [11, 22, 33], writer=writer)
                self.assertEqual(list(obj.xEdges()), [0, 4])
                self.assertEqual(list(obj.vals()), [22])
                self.assertEqual([obj.binAt(x).val() for x in (-2., 6.)], [11, 33])

    def test_sparse_flows_at_text_precision(self):
        for limit in (1.0000000001, 1.0000002, 1.0000006):
            axis = [{'low': 0, 'high': 1}, {'low': 1, 'high': limit},
                    {'low': limit, 'high': float('inf')}]
            with self.subTest(limit=limit):
                # Check edge uniqueness before passing the file to YODA.
                obj, = self._explicit_estimates([axis], [11, '-', 33])
                self.assertEqual(list(obj.maskedBins()), [] if limit < 1.0000005 else [2])
                self.assertEqual(list(obj.vals()), [11])
                self.assertEqual(obj.binAt(2.).val(), 33)
                exact, = self._explicit_estimates([axis], [11, '-', 33], writer='yodah5')
                self.assertEqual(list(exact.xEdges()), [0, 1, limit])
                self.assertEqual(list(exact.maskedBins()), [2])
                self.assertEqual(exact.binAt(2.).val(), 33)

    def test_sparse_flows_preserve_other_groups(self):
        # One group ends in a flow while another has two more finite bins.
        for sign in (-1, 1):
            bins = [(0, 1), (1, 2), (2, 3), (0, 1), (1, float('inf'))]
            axis = [{'low': min(sign*a, sign*b), 'high': max(sign*a, sign*b)} for a, b in bins]
            group = [{'low': i, 'high': i+1} for i in (0, 0, 0, 1, 1)]
            for writer in ('yoda', 'yodah5'):
                with self.subTest(writer=writer, sign=sign):
                    obj, = self._explicit_estimates([axis, group], [11, 22, 33, 44, 55], writer=writer)
                    self.assertEqual([obj.binAt(sign*x, .5).val() for x in (.5, 1.5, 2.5)], [11, 22, 33])
                    self.assertEqual([obj.binAt(sign*x, 1.5).val() for x in (.5, 1.5)], [44, 55])

    def test_sparse_flows_decimal_boundary_is_order_independent(self):
        # The reconstructed -0.09999999999999998 puts -0.1 in the wrong cell.
        bins = [(-2, -.1), (-.1, 1), (-2, -.1), (-.1, float('inf'))]
        group = [{'low': i, 'high': i+1} for i in (0, 0, 1, 1)]
        for sign in (-1, 1):
            axis = [{'low': min(sign*a, sign*b), 'high': max(sign*a, sign*b)} for a, b in bins]
            for step in (1, -1):
                axes = [axis[::step], group[::step]]
                for writer in ('yoda', 'yodah5'):
                    with self.subTest(sign=sign, step=step, writer=writer):
                        with self.assertLogs(Writer.get_concrete_class(writer).__module__, 'WARNING') as logs:
                            obj, = self._explicit_estimates(axes, [11, 22, 33, 44][::step], writer=writer)
                        values = [obj.binAt(sign*x, g).val() for g in (.5, 1.5) for x in (-1.05, .4)]
                        self.assertEqual(values, [11, 22, 33, 44])
                        warning, = logs.output
                        self.assertIn('shared axis', warning)

    def test_sparse_flows_choose_open_side_after_rounding(self):
        # The shared threshold rounds to 1 in text. HDF5 keeps both edges.
        t = 1.0000000001
        group = [{'low': i, 'high': i+1} for i in (0, 0, 1, 1)]
        for sign in (-1, 1):
            bins = [(0, 1), (1, 2), (t, 2), (float('-inf'), t)]
            axis = [{'low': min(sign*a, sign*b), 'high': max(sign*a, sign*b)} for a, b in bins]
            for order in ((0, 1, 2, 3), (0, 1, 3, 2)):
                axes = [[axis[i] for i in order], group]
                for writer in ('yoda', 'yodah5'):
                    with self.subTest(sign=sign, order=order, writer=writer):
                        with self.assertLogs(Writer.get_concrete_class(writer).__module__, 'WARNING') as logs:
                            obj, = self._explicit_estimates(axes, [11*(i+1) for i in order], writer=writer)
                        probe = .5 if writer == 'yoda' else (1+t)/2
                        self.assertEqual([obj.binAt(sign*x, .5).val() for x in (.5, 1.5)], [11, 22])
                        self.assertEqual([obj.binAt(sign*x, 1.5).val() for x in (probe, 1.5)], [44, 33])
                        warning, = logs.output
                        self.assertIn('shared axis', warning)

    def test_sparse_flows_keep_finite_boundary(self):
        # The second group's underflow prints at the first group's upper
        # limit. It must not move the first measurement into the overflow.
        group = [{'low': i, 'high': i+1} for i in (0, 0, 1, 1)]
        for low, high, threshold, center in ((1.9999994, 2., 1.9999996, None),
                                             (0., 1.0000004, 1., 1.)):
            for sign in (-1, 1):
                bins = [(low, high), (high, math.inf), (-math.inf, threshold), (2., 3.)]
                axis = [{'low': min(sign*a, sign*b), 'high': max(sign*a, sign*b)} for a, b in bins]
                if center is not None:
                    axis[0]['value'] = sign*center
                for step in (1, -1):
                    for writer in ('yoda', 'yodah5'):
                        with self.subTest(high=high, sign=sign, step=step, writer=writer):
                            axes = [axis[::step], group[::step]]
                            with self.assertLogs(Writer.get_concrete_class(writer).__module__, 'WARNING') as logs:
                                obj, = self._explicit_estimates(axes, [11, 22, 33, 44][::step], writer=writer)
                            first = (high+low)/2
                            if writer == 'yodah5' and center is not None:
                                first = center
                            probes = [(first, .5), (high+.5, .5), ((low+threshold)/2, 1.5), (2.5, 1.5)]
                            self.assertEqual([obj.binAt(sign*x, g).val() for x, g in probes], [11, 22, 33, 44])
                            warning, = logs.output
                            self.assertIn('shared axis', warning)

    def test_sparse_flows_keep_error_boundary(self):
        # The uncertainty places an edge at the overflow threshold, not
        # at the declared high limit. Both limits round to the center.
        point = {'low': 0, 'high': 1.0000002, 'value': 1.,
                 'errors': [{'asymerror': {'minus': -1., 'plus': 4.e-7}}]}
        for threshold in (None, 0., 1.):
            axis = [point, {'low': 1.0000004, 'high': math.inf}, {'low': 2., 'high': 3.}]
            groups = [0, 0, 1]
            probes = [(.5, .5), (1.5, .5), (2.5, 1.5)]
            values = [11, 22, 44]
            if threshold is not None:
                axis.append({'low': -math.inf, 'high': threshold})
                groups.append(1)
                probes.append((threshold-.5, 1.5))
                values.append(33)
            group = [{'low': i, 'high': i+1} for i in groups]
            for step in (1, -1):
                for writer in ('yoda', 'yodah5'):
                    with self.subTest(threshold=threshold, step=step, writer=writer):
                        axes = [axis[::step], group[::step]]
                        with self.assertLogs(Writer.get_concrete_class(writer).__module__, 'WARNING') as logs:
                            obj, = self._explicit_estimates(axes, values[::step], writer=writer)
                        positions = list(probes)
                        if writer == 'yodah5':
                            positions[0] = (1., .5)
                        self.assertEqual([obj.binAt(*p).val() for p in positions], values)
                        warning, = logs.output
                        self.assertIn('shared axis', warning)

    def test_sparse_flows_leave_distinct_centers_in_place(self):
        # The lower error edge prints at the declared upper limit. The
        # measured center already has a free cell, even if a different
        # slice has an open interval ending at that same printed edge.
        for sign in (-1, 1):
            for n in (3, 4):
                bins = [(-math.inf, .5), (.5, 1.0000004), (0., .25), (-math.inf, 1.)]
                axis = [{'low': min(sign*a, sign*b), 'high': max(sign*a, sign*b)} for a, b in bins[:n]]
                axis[1].update(value=sign*1.0000003, errors=[{'symerror': 3.e-7}])
                group = [{'low': i, 'high': i+1} for i in (0, 0, 1, 2)[:n]]
                probes = [(.4, .5), (1.0000003, .5), (.125, 1.5), (.4, 2.5)][:n]
                values = [11, 22, 33, 44][:n]
                for step in (1, -1):
                    for writer in ('yoda', 'yodah5'):
                        with self.subTest(sign=sign, n=n, step=step, writer=writer):
                            axes = [axis[::step], group[::step]]
                            with self.assertLogs(Writer.get_concrete_class(writer).__module__, 'WARNING') as logs:
                                obj, = self._explicit_estimates(axes, values[::step], writer=writer)
                            self.assertEqual([obj.binAt(sign*x, g).val() for x, g in probes], values)
                            warning, = logs.output
                            self.assertIn('shared axis', warning)

    def test_sparse_flows_keep_midpoints_on_the_printed_grid(self):
        # A different slice contributes the first raw edge that prints as
        # 2. The midpoint of the narrow interval still lies below 2.
        group = [{'low': i, 'high': i+1} for i in (0, 0, 1, 1)]
        bins = [(1.9999994, 2.), (2., 3.), (-math.inf, 1.9999996), (1.9999996, 3.)]
        for sign in (-1, 1):
            axis = [{'low': min(sign*a, sign*b), 'high': max(sign*a, sign*b)} for a, b in bins]
            for step in (1, -1):
                for writer in ('yoda', 'yodah5'):
                    with self.subTest(sign=sign, step=step, writer=writer):
                        axes = [axis[::step], group[::step]]
                        series = [[11, v, 33, 44][::step] for v in (22, '-')]
                        with self.assertLogs(Writer.get_concrete_class(writer).__module__, 'WARNING') as logs:
                            full, sparse = self._explicit_estimates(axes, *series, writer=writer)
                        for obj in (full, sparse):
                            probes = [(1.9999997, .5), (1.9999995, 1.5), (2.5, 1.5)]
                            self.assertEqual([obj.binAt(sign*x, g).val() for x, g in probes], [11, 33, 44])
                        self.assertEqual(full.binAt(sign*2.5, .5).val(), 22)
                        self.assertTrue(math.isnan(sparse.binAt(sign*2.5, .5).val()))
                        self.assertFalse(any('omitted' in line for line in logs.output))

    def test_sparse_flows_separate_an_interior_threshold_from_a_finite_error(self):
        # The error interval prints entirely at the next edge. A lower
        # slice prevents clipping the grid at the first flow threshold.
        k = 2000000.
        group = [{'low': i, 'high': i+1} for i in (0, 0, 1, 2)]
        probes = [(-.5, .5), (.75, .5), (-1.5, 1.5), (.375, 2.5)]
        for sign in (-1, 1):
            for left in (.625, 0.):
                axis = [self._rounded_interval(sign, -math.inf, 0.),
                        self._rounded_interval(sign, 0., 1.5, left, .875),
                        self._rounded_interval(sign, -2., -1.),
                        self._rounded_interval(sign, -math.inf, .625)]
                for i in (0, 3):
                    del axis[i]['value']
                for step in (1, -1):
                    for writer in ('yoda', 'yodah5'):
                        with self.subTest(sign=sign, left=left, step=step, writer=writer):
                            axes = [column[::step] for column in (axis, group)[::step]]
                            series = [[11, 22, 33, 44], [11, 22, 33, '-'], [11, 22, '-', 44]]
                            with self.assertLogs(Writer.get_concrete_class(writer).__module__, 'WARNING') as logs:
                                estimates = self._explicit_estimates(axes, *(s[::step] for s in series), writer=writer)
                            self.assertEqual(len(estimates), len(series))
                            self.assertFalse(any('omitted' in line for line in logs.output))
                            for obj, values in zip(estimates, series):
                                for (x, g), value in zip(probes, values):
                                    got = obj.binAt(*(sign*(k+x), g)[::step]).val()
                                    if value == '-':
                                        self.assertTrue(math.isnan(got))
                                    else:
                                        self.assertEqual(got, value)

    def test_sparse_flows_keep_close_edges_that_print_differently(self):
        # The other group's upper edge and the lower error bound can
        # satisfy isclose but lie on opposite sides of a rounding cut.
        k = 2000000.
        group = [{'low': i, 'high': i+1} for i in (0, 1, 0)]
        for sign in (-1, 1):
            for gap in (1/2048, 1/128):
                axis = [self._rounded_interval(sign, -math.inf, .125),
                        self._rounded_interval(sign, -2., .5+gap),
                        self._rounded_interval(sign, .125, 1.75, .5-1/2048, 1.625)]
                del axis[0]['value']
                for step in (1, -1):
                    for writer in ('yoda', 'yodah5'):
                        with self.subTest(sign=sign, gap=gap, step=step, writer=writer):
                            axes = [axis[::step], group[::step]]
                            with self.assertLogs(Writer.get_concrete_class(writer).__module__, 'WARNING') as logs:
                                obj, = self._explicit_estimates(axes, [11, 33, 22][::step], writer=writer)
                            self.assertFalse(any('omitted' in line for line in logs.output))
                            probes = [(-.5, .5), (-.75, 1.5), (.9375, .5)]
                            self.assertEqual([obj.binAt(sign*(k+x), g).val() for x, g in probes], [11, 33, 22])

    def test_explicit_limits_keep_printable_gaps_at_close_thresholds(self):
        k = 2000000.
        for sign in (-1, 1):
            for gap in (1/2048, 1/128):
                for flow in (False, True):
                    with self.subTest(sign=sign, gap=gap, flow=flow):
                        limit = .5-gap
                        point = self._rounded_interval(sign, limit, 1.75, .5+1/2048, 1.625)
                        axis = [point]
                        if flow:
                            threshold = self._rounded_interval(sign, -math.inf, limit)
                            del threshold['value']
                            axis.append(threshold)
                        obj, = self._explicit_estimates([axis], [22, 11][:len(axis)])
                        self.assertEqual(obj.binAt(point['value']).val(), 22)
                        self.assertTrue(math.isnan(obj.binAt(sign*(k+.75)).val()))
                        if flow:
                            self.assertEqual(obj.binAt(sign*(k-.5)).val(), 11)

    def test_sparse_flows_reject_error_bin_past_the_finite_limit(self):
        # An adjacent raw bin exists but starts at the printed upper
        # limit. It cannot contain this measurement after serialization.
        group = [{'low': i, 'high': i+1} for i in (0, 0, 1, 1)]
        for sign in (-1, 1):
            bounds = [(-math.inf, 1.9999994), (1.9999994, 2.0000004),
                      (1., 1.9999996), (2.0000004, 3.)]
            axis = [{'low': min(sign*a, sign*b), 'high': max(sign*a, sign*b)} for a, b in bounds]
            for minus in (-1.e-7, -3.e-7):
                errors = (sign*minus, sign*7.e-7)
                axis[1].update(value=sign*1.9999997,
                               errors=[{'asymerror': {'minus': min(errors), 'plus': max(errors)}}])
                for step in (1, -1):
                    with self.subTest(sign=sign, minus=minus, step=step):
                        axes = [axis[::step], group[::step]]
                        with self.assertLogs(Writer.get_concrete_class('yoda').__module__, 'WARNING') as logs:
                            obj, = self._explicit_estimates(axes, [11, 22, 33, 44][::step])
                        probes = [(1.5, .5), (1.9999997, .5), (1.4999998, 1.5), (2.5, 1.5)]
                        self.assertEqual([obj.binAt(sign*x, g).val() for x, g in probes], [11, 22, 33, 44])
                        self.assertFalse(any('omitted' in line for line in logs.output))

    def test_sparse_flows_keep_the_error_bin_when_the_threshold_is_missing(self):
        # A different slice ends at the lower error edge. Rounding that
        # edge can put the center in the cell occupied by the underflow.
        threshold, center = 1.9999994, 1.9999997
        group = [{'low': i, 'high': i+1} for i in (0, 0, 1)]
        for sign in (-1, 1):
            bins = [(-math.inf, threshold), (threshold, 2.0000006), (1., 1.9999996)]
            for minus in (-1.e-7, -3.e-7):
                axis = [{'low': min(sign*a, sign*b), 'high': max(sign*a, sign*b)} for a, b in bins]
                errors = (sign*minus, sign*9.e-7)
                axis[1].update(value=sign*center,
                               errors=[{'asymerror': {'minus': min(errors), 'plus': max(errors)}}])
                for step in (1, -1):
                    for writer in ('yoda', 'yodah5'):
                        with self.subTest(sign=sign, minus=minus, step=step, writer=writer):
                            axes = [axis[::step], group[::step]]
                            values = [11, 22, 33]
                            with self.assertLogs(Writer.get_concrete_class(writer).__module__, 'WARNING') as logs:
                                obj, = self._explicit_estimates(axes, values[::step], writer=writer)
                            # With the threshold present, the printed grid
                            # can represent the center at its true position.
                            x = 2.0000003 if writer == 'yoda' and minus == -1.e-7 else center
                            probes = [(1.5, .5), (x, .5), (1.4999998, 1.5)]
                            self.assertEqual([obj.binAt(sign*a, g).val() for a, g in probes], values)
                            warning, = logs.output
                            self.assertIn('shared axis', warning)

                            # Moving just the flow to a different group
                            # frees the cell containing the exact center.
                            free = [{'low': 2, 'high': 3}] + group[1:]
                            with self.assertLogs(Writer.get_concrete_class(writer).__module__, 'WARNING') as logs:
                                obj, = self._explicit_estimates([axis[::step], free[::step]],
                                                                values[::step], writer=writer)
                            probes = [(1.5, 2.5), (center, .5), (1.4999998, 1.5)]
                            self.assertEqual([obj.binAt(sign*a, g).val() for a, g in probes], values)
                            warning, = logs.output
                            self.assertIn('shared axis', warning)

    def test_sparse_flows_keep_disjoint_neighbors_with_error_edges(self):
        # The lower error edge rounds up to 2. The center still belongs
        # to the left cell, even when the next measurement is masked.
        group = [{'low': i, 'high': i+1} for i in (0, 0, 1, 1)]
        for sign in (-1, 1):
            bins = [(1.9999994, 2.), (2., 3.), (1., 1.9999996), (-math.inf, 1.)]
            axis = [{'low': min(sign*a, sign*b), 'high': max(sign*a, sign*b)} for a, b in bins]
            errors = (-sign*1.e-7, sign*3.e-7)
            axis[0].update(value=sign*1.9999997,
                           errors=[{'asymerror': {'minus': min(errors), 'plus': max(errors)}}])
            for step in (1, -1):
                for writer in ('yoda', 'yodah5'):
                    with self.subTest(sign=sign, step=step, writer=writer):
                        axes = [axis[::step], group[::step]]
                        series = [[11, v, 33, 44][::step] for v in (22, '-')]
                        full, sparse = self._explicit_estimates(axes, *series, writer=writer)
                        for obj in (full, sparse):
                            probes = [(1.9999997, .5), (1.5, 1.5), (.5, 1.5)]
                            self.assertEqual([obj.binAt(sign*x, g).val() for x, g in probes], [11, 33, 44])
                        self.assertEqual(full.binAt(sign*2.5, .5).val(), 22)
                        self.assertTrue(math.isnan(sparse.binAt(sign*2.5, .5).val()))

    def test_sparse_flows_refine_disjoint_rows_in_one_cell(self):
        # Projecting the second group onto X covers the separator of the
        # first group's bins. Only the first group needs that separator.
        k = 2000000.
        group = [{'low': i, 'high': i+1} for i in (0, 0, 1, 1)]
        for sign in (-1, 1):
            bounds = [(-2.625, -1.125), (-1.125, .875), (-1.625, -.375), (-math.inf, -2.625)]
            axis = [{'low': min(sign*(k+a), sign*(k+b)), 'high': max(sign*(k+a), sign*(k+b))}
                    for a, b in bounds]
            axis[2]['value'] = sign*(k-1.25)
            for entry, x, minus, plus in ((axis[0], -1.875, -.75, .25), (axis[1], -.125, -.25, 1.)):
                errors = (sign*minus, sign*plus)
                entry.update(value=sign*(k+x), errors=[{'asymerror': {'minus': min(errors), 'plus': max(errors)}}])
            for step in (1, -1):
                for writer in ('yoda', 'yodah5'):
                    with self.subTest(sign=sign, step=step, writer=writer):
                        axes = [axis[::step], group[::step]]
                        obj, = self._explicit_estimates(axes, [11, 22, 33, 44][::step], writer=writer)
                        probes = [(-1.875, .5), (-.125, .5), (-1.25, 1.5), (-4., 1.5)]
                        self.assertEqual([obj.binAt(sign*(k+x), g).val() for x, g in probes], [11, 22, 33, 44])
                        if writer == 'yoda':
                            self.assertIn(sign*(k-1), obj.xEdges())

    def test_sparse_flows_repeats_use_coordinates_not_error_labels(self):
        point = {'low': 1.9999994, 'high': 2.0000006, 'value': 1.9999997,
                 'errors': [{'asymerror': {'minus': -1.e-7, 'plus': 9.e-7}}]}
        for variant in ('label', 'midpoint'):
            axis = [{'low': -math.inf, 'high': 1.9999994}, point, {'low': 1., 'high': 1.9999996}, deepcopy(point)]
            group = [{'low': i, 'high': i+1} for i in (0, 0, 1, 0)]
            if variant == 'label':
                axis[-1]['errors'][0]['label'] = 'independent'
            else:
                group[-1]['value'] = .5
            for step in (1, -1):
                for writer in ('yoda', 'yodah5'):
                    with self.subTest(variant=variant, step=step, writer=writer):
                        axes = [axis[::step], group[::step]]
                        with self.assertLogs(Writer.get_concrete_class(writer).__module__, 'WARNING') as logs:
                            obj, = self._explicit_estimates(axes, [11, 22, 33, 44][::step], writer=writer)
                        expected = [11, 22 if step == 1 else 44, 33]
                        probes = [(1.5, .5), (2.0000003, .5), (1.4999998, 1.5)]
                        self.assertEqual([obj.binAt(*p).val() for p in probes], expected)
                        warning, = [line for line in logs.output if 'omitted' in line]
                        self.assertIn('[4 -> 2]' if step == 1 else '[3 -> 1]', warning)

    def test_sparse_flows_compare_explicit_and_inferred_midpoints(self):
        # The exact decimal midpoint can differ from the result of both
        # binary formulas. Two explicit centers are still distinct.
        point = {'low': 1.9999994, 'high': 2.0000006, 'value': 1.9999997,
                 'errors': [{'asymerror': {'minus': -1.e-7, 'plus': 9.e-7}}]}
        axis = [{'low': -math.inf, 'high': 1.9999994}, point, {'low': 1., 'high': 1.9999996}, deepcopy(point)]
        for low, high, mid in ((-1., .4, -.3), (.1, .2, .15), (-.6, 1.1, .25)):
            inferred = low + (high - low) * .5
            self.assertNotEqual(inferred, mid)
            for explicit in (None, mid, inferred):
                for last in (mid, inferred):
                    group = [{'low': low, 'high': high} for _ in axis]
                    group[2] = {'low': high, 'high': 2.}
                    if explicit is not None:
                        group[1]['value'] = explicit
                    group[-1]['value'] = last
                    for step in (1, -1):
                        with self.subTest(mid=mid, explicit=explicit, last=last, step=step):
                            axes = [axis[::step], group[::step]]
                            with self.assertLogs(Writer.get_concrete_class('yoda').__module__, 'WARNING') as logs:
                                obj, = self._explicit_estimates(axes, [11, 22, 33, 44][::step])
                            self.assertEqual(obj.binAt(1.4999998, 1.2).val(), 33)
                            warning, = [line for line in logs.output if 'omitted' in line]
                            if explicit is None or explicit == last:
                                self.assertEqual(obj.binAt(1.5, mid).val(), 11)
                                self.assertEqual(obj.binAt(2.0000003, mid).val(), 22 if step == 1 else 44)
                                self.assertIn('[4 -> 2]' if step == 1 else '[3 -> 1]', warning)
                            else:
                                self.assertTrue(math.isnan(obj.binAt(2.0000003, mid).val()))
                                self.assertIn('omitted 2 input', warning)

    def test_sparse_flows_only_omit_the_repeated_coordinate(self):
        # Repeated finite points can share the cell immediately to the
        # left of the overflow. Only the repeat is unrepresentable.
        group = [{'low': i, 'high': i+1} for i in (0, 0, 1, 1, 0)]
        for point in ({'low': 0., 'high': 1.0000004, 'value': 1.},
                      {'low': 0., 'high': 1.0000002, 'value': 1.,
                       'errors': [{'asymerror': {'minus': -1., 'plus': 4.e-7}}]}):
            axis = [point, {'low': 1.0000004, 'high': math.inf},
                    {'low': -math.inf, 'high': 1.}, {'low': 2., 'high': 3.}, deepcopy(point)]
            for order in ((0, 1, 2, 3, 4), (1, 0, 2, 3, 4), (4, 3, 2, 1, 0)):
                axes = [[column[i] for i in order] for column in (axis, group)]
                for writer in ('yoda', 'yodah5'):
                    with self.subTest(point=point, order=order, writer=writer):
                        values = [11*(i+1) for i in order]
                        with self.assertLogs(Writer.get_concrete_class(writer).__module__, 'WARNING') as logs:
                            obj, = self._explicit_estimates(axes, values, writer=writer)
                        first = 1 if order[0] == 1 else 0
                        x = .5 if writer == 'yoda' else 1.
                        probes = [(x, .5), (1.5, .5), (.5, 1.5), (2.5, 1.5)]
                        self.assertEqual([obj.binAt(*p).val() for p in probes], [values[first], 22, 33, 44])
                        warning, = [line for line in logs.output if 'omitted' in line]
                        self.assertIn(f'[5 -> {first+1}]', warning)

    def test_sparse_flows_keep_opposite_limits(self):
        # The two open intervals share a slice. Another slice spans both
        # thresholds, either with an empty gap or with a finite bin.
        group = [{'low': i, 'high': i+1} for i in (0, 0, 1, 1)]
        near = 1.0000000001
        for start, left, right in ((1.5, 1.125, 1.375), (1, 1.25, 1.25),
                                   (1, near, near), (1.5, 1.25, 1.2500000001)):
            bins = [(0, 1), (start, start+1), (-math.inf, left), (right, math.inf)]
            for sign in (-1, 1):
                axis = [{'low': min(sign*a, sign*b), 'high': max(sign*a, sign*b)} for a, b in bins]
                for order in ((0, 1, 2, 3), (0, 1, 3, 2)):
                    axes = [[axis[i] for i in order], group]
                    for writer in ('yoda', 'yodah5'):
                        with self.subTest(limits=(left, right), sign=sign, order=order, writer=writer):
                            with self.assertLogs(Writer.get_concrete_class(writer).__module__, 'WARNING') as logs:
                                obj, = self._explicit_estimates(axes, [11*(i+1) for i in order], writer=writer)
                            lo, hi = (round(left, 6), round(right, 6)) if writer == 'yoda' else (left, right)
                            edges = sorted({sign*x for x in (0, 1, lo, hi, start, start+1)})
                            self.assertEqual(list(obj.xEdges()), edges)
                            finite = [.5, start+.5]
                            adjacent = [.5 if lo == 1 else (1+lo)/2, 1.45]
                            self.assertEqual([obj.binAt(sign*x, .5).val() for x in finite], [11, 22])
                            self.assertEqual([obj.binAt(sign*x, 1.5).val() for x in adjacent], [33, 44])
                            if lo < hi:
                                self.assertTrue(math.isnan(obj.binAt(sign*(lo+hi)/2, 1.5).val()))
                                self.assertIn(obj.localToGlobalIndex(3, 2), obj.maskedBins())
                            warning, = logs.output
                            self.assertIn('shared axis', warning)

    @insert_path('yaml_inf')
    @insert_data_as_file('yoda/with_overflows.yoda')
    def test_parse_with_overflows(self, yaml_simple_path, yoda_template):
        output_file_path = os.path.join(self.current_tmp, 'datafile.yoda')
        hepdata_converter.convert(yaml_simple_path, output_file_path,
                                  options={'output_format': 'yoda',
                                           'validator_schema_version': '0.1.0',
                                           'rivet_analysis_name': 'OVERFLOW_TEST'})

        self.assertNotEqual(os.stat(output_file_path).st_size, 0, 'output yoda file is empty')
        with open(output_file_path, 'r') as f:
            self.assertMultiLineAlmostEqual(f, yoda_template)

    @insert_path('yaml_full')
    @insert_path('yoda/full.yoda.h5')
    def test_parse_h5(self, yaml_simple_path, yoda_template):
        output_file_path = os.path.join(self.current_tmp, 'datafile.yoda.h5')
        hepdata_converter.convert(yaml_simple_path, output_file_path,
                                  options={'output_format': 'yoda.h5',
                                           'validator_schema_version': '0.1.0',
                                           'hepdata_doi': '10.17182/hepdata.62535.v1',
                                           'rivet_analysis_name': 'ATLAS_2012_I1203852',
                                           'rivet_ref_match': 'd01'})

        self.assertEqual(os.stat(output_file_path).st_size, os.stat(yoda_template).st_size, 'output yoda.h5 file has wrong size')

    @insert_path('yaml_typemix')
    @insert_data_as_file('yoda/typemix.yoda')
    def test_mixed_types(self, yaml_simple_path, yoda_template):
        output_file_path = os.path.join(self.current_tmp, 'datafile.yoda')
        hepdata_converter.convert(yaml_simple_path, output_file_path,
                                  options={'output_format': 'yoda',
                                           'validator_schema_version': '0.1.0',
                                           'hepdata_doi': '10.17182/hepdata.97041.v2',
                                           'rivet_analysis_name': 'ATLAS_2021_I1839446'})

        self.assertNotEqual(os.stat(output_file_path).st_size, 0, 'output yoda file is empty')
        with open(output_file_path, 'r') as f:
            self.assertMultiLineAlmostEqual(f, yoda_template)
