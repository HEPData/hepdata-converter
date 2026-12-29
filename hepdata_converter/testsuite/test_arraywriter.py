import os
from copy import deepcopy
from pathlib import Path

import ROOT
import yaml
from hepdata_converter import convert
from hepdata_converter.parsers import ParsedData, Table
from hepdata_converter.parsers.yaml_parser import YAML
from hepdata_converter.testsuite import insert_path
from hepdata_converter.testsuite.test_writer import WriterTestSuite
from hepdata_converter.writers import Writer


class ArrayWriterTestSuite(WriterTestSuite):
    @insert_path('yaml_full')
    def test_select_table(self, submission_filepath):
        csv_content = convert(submission_filepath, options={'input_format': 'yaml',
                                                                 'output_format': 'csv',
                                                                 'validator_schema_version': '0.1.0',
                                                                 'table': os.path.join(submission_filepath, 'data1.yaml')})

        csv_content = convert(submission_filepath, options={'input_format': 'yaml',
                                                                 'output_format': 'csv',
                                                                 'validator_schema_version': '0.1.0',
                                                                 'table': 'Table 1'})

        csv_content = convert(submission_filepath, options={'input_format': 'yaml',
                                                                 'output_format': 'csv',
                                                                 'validator_schema_version': '0.1.0',
                                                                 'table': 0})


class LegacyBinRangeTestSuite(WriterTestSuite):
    def setUp(self):
        super().setUp()
        self.path = Path(self.current_tmp)
        submission = {'name': 'Table 1', 'data_file': 'data.yaml', 'description': 'Legacy bins', 'keywords': []}
        self.values = [{'value': '-2e-1--1E-1'}, {'value': '1-1.5'}, {'value': '800 - 1000'},
                       {'low': 1000, 'high': 1200, 'value': 1100}]
        data = {'independent_variables': [{'header': {'name': 'X'}, 'values': self.values}],
                'dependent_variables': [{'header': {'name': 'Y'},
                                         'values': [{'value': y} for y in (10, 20, 30, 40)]}]}
        (self.path / 'submission.yaml').write_text(yaml.safe_dump(submission))
        (self.path / 'data.yaml').write_text(yaml.safe_dump(data))
        self.parsed = YAML(validator_schema_version='0.1.0').parse(self.current_tmp)

    def _write_root(self, filename='out.root'):
        output = str(self.path / filename)
        Writer.get_concrete_class('root')().write(self.parsed, output)
        f = ROOT.TFile.Open(output)
        self.addCleanup(f.Close)
        return f

    def _custom_table(self, *axes):
        data = {'independent_variables': [{'header': {'name': f'A{i}'}, 'values': values}
                                          for i, values in enumerate(axes)],
                'dependent_variables': [{'header': {'name': 'F'}, 'values': [{'value': 10}, {'value': 20}]}]}
        return ParsedData({}, [Table(index=1, data=data)])

    def _two_row_yoda(self, parsed):
        original = deepcopy(parsed.tables[0].data)
        output = self.path / 'custom.yoda'
        Writer.get_concrete_class('yoda')().write(parsed, str(output))
        self.assertEqual(parsed.tables[0].data, original)
        lines = output.read_text().splitlines()
        self.assertEqual([float(line.split()[0]) for line in lines if line[:1].isdigit()], [10, 20])
        return next(line for line in lines if line.startswith('Edges(A1)'))

    def test_yoda_errors_on_sibling_axis_keep_range_labels(self):
        # The first error bar can produce the same YODA label as the second row.
        for errors in ([{'symerror': 0.5}], [{'symerror': '50%'}],
                       [{'asymerror': {'minus': -0.5, 'plus': 0.5}}], [{'symerror': 0}], []):
            with self.subTest(errors=errors):
                parsed = self._custom_table([{'value': '0 - 1'}, {'value': '0.0 - 1.0'}],
                                            [{'value': 1., 'errors': errors}, {'value': '0.5 - 1.5'}])
                edge = self._two_row_yoda(parsed)
                if errors and errors[0].get('symerror') != 0:
                    self.assertIn('["0 - 1", "0.0 - 1.0"]', edge)
                else:
                    self.assertIn('[0.000000e+00, 1.000000e+00]', edge)

    def test_yoda_explicit_bin_errors_keep_range_label(self):
        # Reading the two rounded numeric edges at 10 can abort the native reader.
        for label in ('10 - 20', '10 -\n20'):
            with self.subTest(label=label):
                parsed = self._custom_table([{'low': 0, 'high': 10, 'value': 5, 'errors': [{'symerror': 5.0000001}]},
                                             {'value': label}])
                self.assertTrue(self._two_row_yoda(parsed).endswith(', "10 - 20"]'))

    def test_independent_errors_keep_disjoint_sibling_coordinates(self):
        parsed = self._custom_table([{'value': '10-20'}, {'value': '20-40'}],
                                    [{'value': 2., 'errors': [{'symerror': 0.25}]}, {'value': 3.}])
        original = deepcopy(parsed.tables[0].data)
        explicit = deepcopy(parsed)
        explicit.tables[0].independent_variables[0]['values'] = [{'low': 10, 'high': 20}, {'low': 20, 'high': 40}]
        for fmt in ('yoda', 'yoda1'):
            with self.subTest(fmt=fmt):
                for name, table in [('mixed', parsed), ('explicit', explicit)]:
                    Writer.get_concrete_class(fmt)().write(table, str(self.path / (name + '.yoda')))
                self.assertEqual((self.path / 'mixed.yoda').read_text(), (self.path / 'explicit.yoda').read_text())
        self.parsed = parsed
        graph = self._write_root().Get('Table 1/Graph2D_y1')
        self.assertTrue(graph)
        self.assertEqual([graph.GetX()[i] for i in range(graph.GetN())], [15, 30])
        self.assertEqual([graph.GetEX()[i] for i in range(graph.GetN())], [5, 10])
        self.assertEqual([graph.GetEY()[i] for i in range(graph.GetN())], [0.25, 0])
        self.assertEqual([graph.GetZ()[i] for i in range(graph.GetN())], [10, 20])
        self.assertEqual(parsed.tables[0].data, original)

    def test_yoda_custom_string_values_with_errors(self):
        for first, second in [
                ({'low': 0, 'high': 10, 'value': '5', 'errors': [{'symerror': 5}]}, '10 - 20'),
                ({'value': '0 - 1', 'errors': [{'symerror': 0.5}]}, '1 - 2')]:
            with self.subTest(first=first):
                self._two_row_yoda(self._custom_table([first, {'value': second}]))

    def test_yoda_shared_error_envelope_keeps_three_distinct_bins(self):
        for center, minus, plus in [(5, -5, 25), ('5', '-100%', '500%')]:
            with self.subTest(center=center):
                parsed = self._custom_table([
                    {'low': 0, 'high': 10, 'value': center,
                     'errors': [{'asymerror': {'minus': minus, 'plus': plus}}]},
                    {'value': '10 - 20'},
                    {'low': 20, 'high': 30, 'value': 25,
                     'errors': [{'asymerror': {'minus': -25, 'plus': 5}}]}])
                parsed.tables[0].dependent_variables[0]['values'].append({'value': 30})
                original = deepcopy(parsed.tables[0].data)
                explicit = deepcopy(parsed)
                values = explicit.tables[0].independent_variables[0]['values']
                values[0]['value'] = 5
                values[1] = {'low': 10, 'high': 20}
                for name, table in [('mixed', parsed), ('explicit', explicit)]:
                    Writer.get_concrete_class('yoda')().write(table, str(self.path / (name + '.yoda')))
                data = (self.path / 'mixed.yoda').read_text()
                self.assertEqual(data, (self.path / 'explicit.yoda').read_text())
                self.assertEqual([float(line.split()[0]) for line in data.splitlines() if line[:1].isdigit()],
                                 [10, 20, 30])
                self.assertEqual(parsed.tables[0].data, original)

    def test_yoda_masked_range_keeps_both_explicit_centers(self):
        table = self.parsed.tables[0]
        table.independent_variables[0]['values'] = [
            {'low': 0, 'high': 10, 'value': 5, 'errors': [{'asymerror': {'minus': -5, 'plus': 25}}]},
            {'value': '10 - 20'},
            {'low': 20, 'high': 30, 'value': 25, 'errors': [{'asymerror': {'minus': -25, 'plus': 5}}]}]
        table.dependent_variables[0]['values'] = [{'value': 10}, {'value': '-'}, {'value': 30}]
        output = self.path / 'masked.yoda'
        Writer.get_concrete_class('yoda')().write(self.parsed, str(output))
        data = output.read_text()
        self.assertIn('Edges(A1): ["5 (0.0 - 30.0)", "25 (0.0 - 30.0)"]', data)
        self.assertEqual([float(line.split()[0]) for line in data.splitlines() if line[:1].isdigit()], [10, 30])

    def test_yoda_grid_with_independent_errors_keeps_numeric_ranges(self):
        axes = self.parsed.tables[0].independent_variables
        axes[0]['values'] = [{'value': s} for s in ('10-20', '20-40', '10.0-20.0', '20.0-40.0')]
        axes.append({'header': {'name': 'Q'}, 'values': [
            {'value': y, 'errors': [{'symerror': 0.25}]} for y in (2.25, 2.25, 3.25, 3.25)]})
        output = self.path / 'grid.yoda'
        Writer.get_concrete_class('yoda')().write(self.parsed, str(output))
        data = output.read_text()
        self.assertIn('Edges(A1): [1.000000e+01, 2.000000e+01, 4.000000e+01]', data)
        self.assertCountEqual([float(line.split()[0]) for line in data.splitlines() if line[:1].isdigit()],
                              [10, 20, 30, 40])

    def test_yoda_string_centers_on_either_axis(self):
        axes = [[{'low': 0, 'high': 10, 'value': v, 'errors': [{'symerror': 5}]},
                 {'value': '10 - 20'}] for v in (5, '5')]
        for order in (axes, axes[::-1]):
            with self.subTest(order=order):
                self.assertIn('[0.000000e+00, 1.000000e+01, 2.000000e+01]',
                              self._two_row_yoda(self._custom_table(*order)))

    def test_yoda_error_bars_can_split_an_explicit_interval(self):
        def point(low, center, minus, plus):
            return {'low': low, 'high': low + 10, 'value': center,
                    'errors': [{'asymerror': {'minus': minus, 'plus': plus}}]}

        axes = self.parsed.tables[0].independent_variables
        axes[0]['values'] = [point(0, 3, -3, 27), point(0, 7, -2, 3),
                             {'value': '10 - 20'}, point(20, 25, -25, 5)]
        axes.append({'header': {'name': 'Q'}, 'values': [
            {'value': 1., 'errors': [{'symerror': 0.5}]}, {'value': '0.5 - 1.5'},
            {'value': 'other'}, {'value': 'different'}]})
        explicit = deepcopy(self.parsed)
        explicit.tables[0].independent_variables[0]['values'][2] = {'low': 10, 'high': 20}
        for name, table in [('mixed', self.parsed), ('explicit', explicit)]:
            Writer.get_concrete_class('yoda')().write(table, str(self.path / (name + '.yoda')))
        data = (self.path / 'mixed.yoda').read_text()
        self.assertEqual(data, (self.path / 'explicit.yoda').read_text())
        self.assertCountEqual([float(line.split()[0]) for line in data.splitlines() if line[:1].isdigit()],
                              [10, 20, 30, 40])

    def test_yoda_custom_errors_respect_missing_measurements(self):
        table = self.parsed.tables[0]
        table.independent_variables[0]['values'] = [
            {'value': '0 - 10'}, {'low': 10, 'high': 20, 'value': 15, 'errors': [{'symerror': 1e160}]},
            {'value': '20 - 30'}]
        table.dependent_variables[0]['values'] = [{'value': 10}, {'value': '-'}, {'value': 30}]
        output = self.path / 'sparse.yoda'
        Writer.get_concrete_class('yoda')().write(self.parsed, str(output))
        data = output.read_text()
        self.assertIn('Edges(A1): [0.000000e+00, 1.000000e+01, 2.000000e+01, 3.000000e+01]', data)
        self.assertEqual([float(line.split()[0]) for line in data.splitlines() if line[:1].isdigit()], [10, 30])

    def test_yoda_decimal_error_roundoff_keeps_numeric_edges(self):
        parsed = self._custom_table([{'low': 0.1, 'high': 0.3, 'value': 0.2, 'errors': [{'symerror': 0.1}]},
                                     {'value': '0.3 - 0.5'}])
        self.assertIn('[1.000000e-01, 3.000000e-01, 5.000000e-01]', self._two_row_yoda(parsed))

    def test_yoda_disjoint_ranges_with_dependent_errors(self):
        parsed = self._custom_table([{'value': '0-1'}, {'value': '1-2'}])
        for entry in parsed.tables[0].dependent_variables[0]['values']:
            entry['errors'] = [{'symerror': 1}]
        self.assertIn('[0.000000e+00, 1.000000e+00, 2.000000e+00]', self._two_row_yoda(parsed))

    def test_root_mixed_disjoint_ranges_keep_numeric_graph(self):
        self.parsed = self._custom_table([{'low': 0, 'high': 2}, {'value': '2-4'}],
                                         [{'value': 1}, {'value': 2}])
        original = deepcopy(self.parsed.tables[0].data)
        graph = self._write_root().Get('Table 1/Graph2D_y1')
        self.assertTrue(graph)
        self.assertEqual([graph.GetX()[i] for i in range(graph.GetN())], [1, 3])
        self.assertEqual([graph.GetEX()[i] for i in range(graph.GetN())], [1, 1])
        self.assertEqual([graph.GetZ()[i] for i in range(graph.GetN())], [10, 20])
        self.assertEqual(self.parsed.tables[0].data, original)

    def test_root_bin_edges_and_graph(self):
        f = self._write_root()
        hist = f.Get('Table 1/Hist1D_y1')
        graph = f.Get('Table 1/Graph1D_y1')
        self.assertEqual([hist.GetBinLowEdge(i) for i in range(1, hist.GetNbinsX() + 2)],
                         [-0.2, -0.1, 1, 1.5, 800, 1000, 1200])
        self.assertEqual(graph.GetN(), 4)
        for i, center in enumerate([-0.15, 1.25, 900, 1100]):
            self.assertAlmostEqual(graph.GetX()[i], center)
        self.assertEqual(graph.GetErrorXlow(2), 100)
        self.assertEqual(self.parsed.tables[0].independent_variables[0]['values'], self.values)

    def test_yoda_matches_explicit_bins(self):
        explicit = deepcopy(self.parsed)
        explicit.tables[0].independent_variables[0]['values'][:3] = [
            {'low': -0.2, 'high': -0.1}, {'low': 1, 'high': 1.5}, {'low': 800, 'high': 1000}]
        for fmt in ('yoda', 'yoda1'):
            with self.subTest(fmt=fmt):
                for name, table in [('legacy', self.parsed), ('explicit', explicit)]:
                    Writer.get_concrete_class(fmt)().write(table, str(self.path / (name + '.yoda')))
                self.assertEqual((self.path / 'legacy.yoda').read_text(), (self.path / 'explicit.yoda').read_text())
                self.assertEqual(self.parsed.tables[0].independent_variables[0]['values'], self.values)

    def test_yoda_hdf5_keeps_range_labels_with_multiple_errors(self):
        table = self.parsed.tables[0]
        table.independent_variables[0]['values'] = [{'value': '0-2'}, {'value': '2-4'}]
        table.dependent_variables[0]['values'] = [
            {'value': y, 'errors': [{'label': 'stat', 'symerror': '10%'}, {'label': 'syst', 'symerror': 3}]}
            for y in (10, 20)]
        writer = Writer.get_concrete_class('yodah5')()
        estimate, = writer._write_table(table)

        self.assertEqual(estimate.binAt('0-2').val(), 10)
        self.assertEqual(estimate.binAt('2-4').val(), 20)
        self.assertCountEqual(estimate.sources(), ['stat', 'syst'])

    def test_ranges_mixed_with_explicit_flow_bins(self):
        table = self.parsed.tables[0]
        table.independent_variables[0]['values'] = [
            {'low': -float('inf'), 'high': 0}, {'value': '0-2'}, {'value': '2-4'}, {'low': 4, 'high': float('inf')}]
        table.dependent_variables[0]['values'] = [{'value': y} for y in (10, '-', '-', '-')]
        table.dependent_variables.append({'header': {'name': 'other'},
                                          'values': [{'value': y} for y in ('-', '-', '-', 40)]})
        f = self._write_root()
        for i, slot, val in [(1, 1, 10), (2, 4, 40)]:
            hist = f.Get(f'Table 1/Hist1D_y{i}')
            self.assertEqual(hist.GetXaxis().GetBinLabel(2), '0-2')
            self.assertEqual(hist.GetBinContent(slot), val)

    def test_root_sparse_ranges_with_labels(self):
        table = self.parsed.tables[0]
        table.independent_variables[0]['values'] = [{'value': s} for s in ('0-2', '2-4') * 2]
        table.independent_variables.append({'header': {'name': 'category'},
                                            'values': [{'value': s} for s in ('A', 'A', 'B', 'B')]})
        table.dependent_variables.insert(0, {'header': {'name': 'empty'}, 'values': [{'value': '-'} for _ in range(4)]})
        f = self._write_root()
        self.assertFalse(f.Get('Table 1/Hist2D_y1'))
        self.assertFalse(f.Get('Table 1/Graph2D_y1'))
        hist = f.Get('Table 1/Hist2D_y2')
        self.assertEqual([hist.GetBinContent(1 + i % 2, 1 + i) for i in range(4)], [10, 20, 30, 40])
        self.assertEqual(f.Get('Table 1/Graph2D_y2').GetN(), 4)

    def test_text_exports_keep_range_strings(self):
        options = {'validator_schema_version': '0.1.0'}
        csv = convert(self.current_tmp, options=dict(options, output_format='csv', table=0))
        self.assertIn('800 - 1000,', csv)
        output = convert(self.current_tmp, options=dict(options, output_format='yaml', single_file=True))
        table = list(yaml.safe_load_all(output))[-1]
        self.assertEqual(table['independent_variables'][0]['values'], self.values)

    def test_ambiguous_bins_keep_original_labels(self):
        cases = [['1-1.5', '2-3 GeV', 'A-B', 'other'], ['0-4', '1-3', '4-5', '5-6'],
                 ['0-1', '1-2', '2-2', '2-3'], ['0-1', '1-2', '5-2', '5-6'],
                 ['0-4', '0-8', '8-9', '9-10'], ['1-2', '1.0-2.0', '2-3', '3-4'],
                 ['-1e308 - -5e307', '-5e307 - 0', '0 - 5e307', '5e307 - 1e308'],
                 ['1-2', '2-3', '9007199254740991-9007199254740992', '9007199254740992-9007199254740994']]
        for index, labels in enumerate(cases):
            with self.subTest(labels=labels):
                values = [{'value': s} for s in labels]
                self.parsed.tables[0].independent_variables[0] = {'header': {'name': 'X'}, 'values': values}
                f = self._write_root(f'labels{index}.root')
                hist = f.Get('Table 1/Hist1D_y1')
                self.assertTrue(hist)
                self.assertEqual(hist.GetBinLowEdge(hist.GetNbinsX() + 1), 4.5)
                self.assertEqual([hist.GetXaxis().GetBinLabel(i) for i in range(1, 5)], labels)
                self.assertEqual([hist.GetBinContent(i) for i in range(1, 5)], [10, 20, 30, 40])

    def test_root_keeps_labels_when_axis_arithmetic_overflows(self):
        table = self.parsed.tables[0]
        table.dependent_variables[0]['values'] = [{'value': 10}, {'value': 20}]
        # A gap adds a third bin. ROOT rounds the span when computing its overflow edge.
        cases = [['-8.988465674311579e307 - -4e307', '4e307 - 8.988465674311579e307'],
                 ['0 - 8e307', '8e307 - 1.7e308']]
        for i, labels in enumerate(cases):
            with self.subTest(labels=labels):
                table.independent_variables[0]['values'] = [{'value': s} for s in labels]
                f = self._write_root(f'extreme{i}.root')
                hist = f.Get('Table 1/Hist1D_y1')
                self.assertEqual(hist.GetBinLowEdge(hist.GetNbinsX() + 1), 2.5)
                self.assertEqual([hist.GetXaxis().GetBinLabel(j) for j in (1, 2)], labels)
                self.assertEqual([hist.GetBinContent(j) for j in (1, 2)], [10, 20])

    def test_yoda_preserves_ranges_with_indistinguishable_edges(self):
        cases = [
            [{'value': s} for s in ('0-1', '1-1.0000001', '1.0000001-1.0000002', '1.0000002-2')],
            [{'low': 0, 'high': 1.0000004999}, {'value': '1.0000005001-2'}, {'value': '2-3'}, {'value': '3-4'}],
        ]
        for values in cases:
            with self.subTest(values=values):
                self.parsed.tables[0].independent_variables[0]['values'] = values
                output = self.path / 'narrow.yoda'
                Writer.get_concrete_class('yoda')().write(self.parsed, str(output))
                data = output.read_text()
                self.assertIn('"' + values[1]['value'] + '"', data)
                rows = [float(line.split()[0]) for line in data.splitlines() if line[:1].isdigit()]
                self.assertEqual(rows, [10, 20, 30, 40])

    def test_explicit_center_on_next_bin_boundary(self):
        self.parsed.tables[0].independent_variables[0]['values'] = [
            {'low': 0, 'high': 1, 'value': 1}, {'value': '1-2'}, {'value': '2-3'}, {'value': '3-4'}]
        f = self._write_root()
        hist = f.Get('Table 1/Hist1D_y1')
        self.assertEqual([hist.GetBinContent(i) for i in range(1, 5)], [10, 20, 30, 40])

    def test_overlapping_ranges_keep_2d_measurements(self):
        table = self.parsed.tables[0]
        labels = ['0-4', '1-3'] * 2
        table.independent_variables[0]['values'] = [{'value': s} for s in labels]
        table.independent_variables.append({'header': {'name': 'Q'},
                                            'values': [{'low': i, 'high': i + 1} for i in (0, 0, 1, 1)]})
        for entry in table.dependent_variables[0]['values']:
            entry['errors'] = [{'asymerror': {'minus': -1, 'plus': 2}}]
        f = self._write_root()
        hist = f.Get('Table 1/Hist2D_y1')
        self.assertTrue(hist)
        self.assertEqual([hist.GetXaxis().GetBinLabel(i) for i in range(1, 5)], labels)
        self.assertEqual([hist.GetBinContent(i + 1, i // 2 + 1) for i in range(4)], [10, 20, 30, 40])
        output = self.path / 'labels.yoda'
        Writer.get_concrete_class('yoda')().write(self.parsed, str(output))
        for label in set(labels):
            self.assertIn('"' + label + '"', output.read_text())

    def test_root_repeated_ranges_with_explicit_bins(self):
        table = self.parsed.tables[0]
        table.independent_variables[0]['values'] = [{'value': '20 - 40'}, {'value': '20 - 40'}]
        table.dependent_variables[0]['values'] = [{'value': 10}, {'value': 20}]
        table.independent_variables.append({'header': {'name': 'Q'}})
        cases = [
            ([{'low': 0, 'high': 2}, {'low': 0, 'high': 3}], 2),
            ([{'low': 0, 'high': 1, 'value': 1}, {'low': 1, 'high': 2}], 2),
            ([{'low': 1, 'high': 2}, {'low': 1, 'high': 2.0000000001}], 2),
            ([{'low': 0, 'high': 1}, {'low': 1, 'high': 2}], 1),
        ]
        for i, (bins, nx) in enumerate(cases):
            with self.subTest(bins=bins):
                table.independent_variables[1]['values'] = bins
                f = self._write_root(f'grid{i}.root')
                hist = f.Get('Table 1/Hist2D_y1')
                if not hist and nx == 2:
                    # Overlapping bins may only have a graph representation.
                    graph = f.Get('Table 1/Graph2D_y1')
                    self.assertTrue(graph)
                    self.assertEqual([graph.GetX()[j] for j in range(graph.GetN())], [1, 2])
                    self.assertEqual([graph.GetZ()[j] for j in range(graph.GetN())], [10, 20])
                    continue
                self.assertTrue(hist)
                contents = [hist.GetBinContent(j) for j in range(hist.GetNcells())]
                self.assertCountEqual([v for v in contents if v], [10, 20])
                self.assertEqual(hist.GetNbinsX(), nx)

    def test_unrelated_range_axis_keeps_numeric_edges(self):
        axes = self.parsed.tables[0].independent_variables
        labels = ['0-1', '1-1.0000001', '1.0000001-1.0000002', '1.0000002-2']
        axes[0]['values'] = [{'value': s} for s in labels]
        axes.append({'header': {'name': 'Q'}, 'values': [{'value': s} for s in ('0-2', '2-4') * 2]})
        f = self._write_root()
        hist = f.Get('Table 1/Hist2D_y1')
        self.assertEqual([hist.GetXaxis().GetBinLabel(i) for i in range(1, 5)], labels)
        self.assertEqual(hist.GetNbinsY(), 2)
        self.assertEqual([hist.GetBinContent(i + 1, 1 + i % 2) for i in range(4)], [10, 20, 30, 40])

    def test_root_mixed_ranges_preserve_graph_with_explicit_point(self):
        axes = self.parsed.tables[0].independent_variables
        axes[0]['values'] = [{'value': '0-2'}, {'low': 2, 'high': 4, 'value': 2.5}] * 2
        axes.append({'header': {'name': 'Q'}, 'values': [{'value': q} for q in (1, 1, 2, 2)]})
        f = self._write_root()
        graph = f.Get('Table 1/Graph2D_y1')
        self.assertTrue(graph)
        self.assertEqual([graph.GetZ()[i] for i in range(graph.GetN())], [10, 20, 30, 40])

    def test_yoda_grid_keeps_labels_when_coordinates_would_collapse(self):
        axes = self.parsed.tables[0].independent_variables
        axes.append({'header': {'name': 'Q'}})
        cases = [
            (['0-.000001', '.000001-100'] * 2, [1, 1, 2, 2]),
            (['.99999994-1.00000049', '1.00000049-2'] * 2, [1, 1, 2, 2]),
            (['0-.5', '.5-1', '0.0-.5', '.5-1.0'], ['A B', 'A B', 'A\nB', 'A\nB']),
            (['0-.5', '.5-1', '0.0-.5', '.5-1.0'], ['nan'] * 4),
        ]
        for labels, points in cases:
            with self.subTest(labels=labels, points=points):
                axes[0]['values'] = [{'value': s} for s in labels]
                axes[1]['values'] = [{'value': q} for q in points]
                output = self.path / 'grid.yoda'
                Writer.get_concrete_class('yoda')().write(self.parsed, str(output))
                data = output.read_text()
                self.assertIn('"' + labels[0] + '"', data)
                rows = [float(line.split()[0]) for line in data.splitlines() if line[:1].isdigit()]
                self.assertCountEqual(rows, [10, 20, 30, 40])

    def test_yoda_shared_edge_reconstructed_from_both_sides(self):
        table = self.parsed.tables[0]
        table.dependent_variables[0]['values'] = [{'value': 11}, {'value': 18}]
        table.independent_variables.append({'header': {'name': 'Q'}, 'values': [{'low': 2, 'high': 4}] * 2})
        for edge, numeric in [('.0000013', False), ('.0000015', True)]:
            with self.subTest(edge=edge):
                labels = ['-40-' + edge, edge + '-20']
                table.independent_variables[0]['values'] = [{'value': s} for s in labels]
                output = self.path / 'shared.yoda'
                Writer.get_concrete_class('yoda')().write(self.parsed, str(output))
                data = output.read_text()
                # A repeated numeric edge in the text can abort the YODA reader.
                if numeric:
                    self.assertEqual(data.count(f'{float(edge):.6e}'), 1)
                else:
                    self.assertIn('"' + labels[0] + '"', data)
                rows = [float(line.split()[0]) for line in data.splitlines() if line[:1].isdigit()]
                self.assertCountEqual(rows, [11, 18])

    def test_yoda_shared_edge_next_to_explicit_center(self):
        table = self.parsed.tables[0]
        table.dependent_variables[0]['values'] = [{'value': 10}, {'value': 20}]
        for label, point in [
                ('-10-0.7', {'low': 0.7, 'high': 1.7, 'value': 0.7}),
                ('-10-0.7', {'low': 0.7, 'high': 1.7, 'value': 0.7000000000000001}),
                ('0.1-10', {'low': -0.9, 'high': 0.1, 'value': 0.09999999999999999})]:
            with self.subTest(label=label, point=point):
                table.independent_variables[0]['values'] = [{'value': label}, point]
                output = self.path / 'adjacent.yoda'
                Writer.get_concrete_class('yoda')().write(self.parsed, str(output))
                rows = [float(line.split()[0]) for line in output.read_text().splitlines() if line[:1].isdigit()]
                self.assertCountEqual(rows, [10, 20])

    def test_yoda1_distinct_centers_at_scatter_precision(self):
        table = self.parsed.tables[0]
        table.dependent_variables[0]['values'] = [{'value': 11}, {'value': 18}]
        table.independent_variables[0]['values'] = [{'value': '-.75--.25'}] * 2
        table.independent_variables.append({'header': {'name': 'Q'}, 'values': [
            {'low': 1.0000004, 'high': 1.000001}, {'low': 1.000001, 'high': 1.0000016}]})
        output = self.path / 'scatter.yoda'
        Writer.get_concrete_class('yoda1')().write(self.parsed, str(output))
        rows = [line.split() for line in output.read_text().splitlines() if line.lstrip('-')[:1].isdigit()]
        self.assertCountEqual([float(row[6]) for row in rows], [11, 18])
        self.assertEqual(len({(row[0], row[3]) for row in rows}), 2)

    def test_root_does_not_symmetrize_explicit_bins(self):
        # The nearest double to K + 3 is K + 4. A symmetric error of 3 would
        # make the first interval overlap the second in a TGraph2DErrors.
        k = 2**53
        axes = self.parsed.tables[0].independent_variables
        axes.append({'header': {'name': 'Q'}, 'values': [
            {'low': k + i, 'high': k + i + 6} for i in (0, 0, 6, 6)]})
        for j, bins in enumerate(([{'low': 0, 'high': 2}, {'low': 2, 'high': 4}],
                                  [{'value': '0-2'}, {'value': '2-4'}])):
            with self.subTest(bins=bins):
                axes[0]['values'] = bins * 2
                f = self._write_root(f'large{j}.root')
                hist = f.Get('Table 1/Hist2D_y1')
                nx = 4 if j else 2
                self.assertEqual(hist.GetNbinsX(), nx)
                self.assertEqual([hist.GetBinContent(1 + i % nx, 1 + i // 2) for i in range(4)],
                                 [10, 20, 30, 40])
                self.assertFalse(f.Get('Table 1/Graph2D_y1'))

    def test_root_mixed_axis_keeps_graph_when_midpoint_rounds(self):
        # Rounding the first bin's midpoint gives two slightly different
        # errors. Converting the other row must not drop the entire graph.
        table = self.parsed.tables[0]
        table.dependent_variables[0]['values'] = [{'value': 10}, {'value': 20}]
        mixed = {'header': {'name': 'X'}, 'values': [
            {'low': -40.0, 'high': 1.5e-6}, {'value': '.0000015 - 20'}]}
        grid = {'header': {'name': 'Q'}, 'values': [{'low': 0, 'high': 1}, {'low': 1, 'high': 2}]}
        for i, axes in enumerate(([mixed, grid], [grid, mixed])):
            with self.subTest(axis=i):
                table.independent_variables[:] = axes
                f = self._write_root(f'mixed{i}.root')
                graph = f.Get('Table 1/Graph2D_y1')
                self.assertTrue(graph)
                self.assertEqual(graph.GetN(), 2)
                self.assertEqual([graph.GetZ()[j] for j in range(2)], [10, 20])
                hist = f.Get('Table 1/Hist2D_y1')
                axis = hist.GetYaxis() if i else hist.GetXaxis()
                self.assertEqual(axis.GetBinLabel(2), '.0000015 - 20')
                self.assertEqual([hist.GetBinContent(j, j) for j in (1, 2)], [10, 20])

    def test_decimal_ranges_with_numeric_points(self):
        axes = self.parsed.tables[0].independent_variables
        axes[0]['values'] = [{'value': s} for s in ['100.1-100.2', '100.2-100.3'] * 2]
        axes.append({'header': {'name': 'Q'}, 'values': [{'value': q} for q in (3, 3, 6, 6)]})
        f = self._write_root()
        graph = f.Get('Table 1/Graph2D_y1')
        self.assertTrue(graph)
        self.assertEqual(graph.GetN(), 4)
        for i, center in enumerate([100.15, 100.25] * 2):
            self.assertAlmostEqual(graph.GetX()[i], center)
            self.assertAlmostEqual(graph.GetEX()[i], 0.05)
            self.assertEqual(graph.GetZ()[i], (i + 1) * 10)
