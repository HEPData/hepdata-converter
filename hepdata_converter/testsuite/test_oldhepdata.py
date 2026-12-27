import io

import hepdata_converter
from hepdata_converter.parsers import yaml_parser
from hepdata_converter.parsers.oldhepdata_parser import OldHEPData
from hepdata_converter.testsuite import insert_data_as_file, insert_path
from hepdata_converter.testsuite.test_writer import WriterTestSuite


class OldHEPDataTestSuite(WriterTestSuite):
    """Test suite for OldHEPData parser (and YAML writer).
    These are mostly class tests, and unit tests
    """

    sqrt_s_units = (
        (None, []), ('GeV', [7000.0]), ('GEV', [7000.0]), ('gev', [7000.0]),
        ('g', []), ('e', []), ('v', []), ('Ge', []), ('ev', []), ('TeV', []),
    )

    @insert_data_as_file('oldhepdata/sample.input')
    @insert_path('oldhepdata/yaml')
    def test_parse_submission(self, oldhepdata_file, yaml_path):
        oldhepdata_p = OldHEPData()
        oldhepdata_parsed_data = oldhepdata_p.parse(oldhepdata_file)
        yaml_p = yaml_parser.YAML(validator_schema_version='0.1.0')
        yaml_parsed_data = yaml_p.parse(yaml_path)

        self.assertEqual(yaml_parsed_data, oldhepdata_parsed_data)

    def test_sqrt_s_qualifier(self):
        for units, energies in self.sqrt_s_units:
            with self.subTest(units=units):
                suffix = f' IN {units}' if units else ''
                data = io.StringIO(
                    "*dataset:\n"
                    f"*qual: SQRT(S){suffix} : 7000\n"
                    "*xheader: X\n*yheader: Y\n*data: x : y\n1; 2;\n*dataend:\n"
                )
                table = OldHEPData().parse(data).tables[0]
                qualifier = {'name': 'SQRT(S)', 'value': '7000'}
                if units:
                    qualifier['units'] = units
                self.assertEqual(table.dependent_variables[0]['qualifiers'], [qualifier])
                self.assertEqual(table.energies, energies)

    def test_sqrt_s_header(self):
        for units, energies in self.sqrt_s_units:
            with self.subTest(units=units):
                suffix = f' IN {units}' if units else ''
                data = io.StringIO(
                    "*dataset:\n"
                    f"*xheader: SQRT(S){suffix}\n"
                    "*yheader: Y\n*data: x : y\n7000; 2;\n*dataend:\n"
                )
                table = OldHEPData().parse(data).tables[0]
                header = {'name': 'SQRT(S)'}
                if units:
                    header['units'] = units
                self.assertEqual(table.independent_variables[0]['header'], header)
                self.assertEqual(table.energies, energies)

    @insert_path('oldhepdata/sample.input')
    @insert_path('oldhepdata/yaml')
    def test_cli(self, oldhepdata_path, oldhepdata_yaml_path):
        hepdata_converter._main(
                ['--input-format', 'oldhepdata', '--output-format', 'yaml',
                 oldhepdata_path, self.current_tmp])

        self.assertDirsEqual(oldhepdata_yaml_path, self.current_tmp)

    @insert_data_as_file('oldhepdata/1396331.oldhepdata')
    @insert_path('oldhepdata/1396331-yaml')
    def test_parse_large_old_submission(self, oldhepdata_file, yaml_path):
        print('Testing on oldhepdata/1396331.oldhepdata')
        oldhepdata_p = OldHEPData()
        oldhepdata_parsed_data = oldhepdata_p.parse(oldhepdata_file)

        yaml_p = yaml_parser.YAML(validator_schema_version='0.1.0')
        yaml_parsed_data = yaml_p.parse(yaml_path)

        assert(len(yaml_parsed_data.tables) is len(oldhepdata_parsed_data.tables))
