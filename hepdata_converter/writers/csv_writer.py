from collections import Counter
import csv
from hepdata_converter.common import Option
from hepdata_converter.writers.array_writer import ArrayWriter


class CSV(ArrayWriter):
    help = 'Writes to CSV format, it can write either one table (specified by --table parameter) or all tables from the ' \
           'input file. In the case of one table output must be filepath to the new csv file, in the case of multiple tables ' \
           'the output must be specified to be a directory to which all table files should be written'

    @classmethod
    def options(cls):
        options = ArrayWriter.options()
        options['pack'] = Option('pack', type=bool, default=False, required=False,
                                 help=('If specified, dependent variables will be put in one table, instead of creating one '
                                       'table per dependent variable in CSV file'))
        options['separator'] = Option('separator', type=str, default=',', required=False,
                                      help='Defines separator for CSV file, the default is comma: ","')

        return options

    def __init__(self, *args, **kwargs):
        super(CSV, self).__init__(*args, **kwargs)
        self.extension = 'csv'

    def _write_metadata(self, data_out, table):
        if self.hepdata_doi:
            table_doi = self.hepdata_doi + '/t' + str(table.index)
            data_out.write(f"#: table_doi: {table_doi}\n")
        data_out.write(f"#: name: {table.metadata['name']}\n")
        data_out.write(f"#: description: {table.metadata['description']}\n")
        data_out.write(f"#: data_file: {table.metadata['data_file']}\n")

        #license:
        if 'data_license' in table.metadata and table.metadata['data_license']:
            license_text = (table.metadata['data_license'].get('name') or '') + ' ' + \
                           (table.metadata['data_license'].get('url') or '') + ' ' + \
                           (table.metadata['data_license'].get('description') or '')

            data_out.write(f"#: data_license: {license_text}\n")

        for keyword in table.metadata.get('keywords', []):
            data_out.write(f"#: keyword {keyword['name']}: {' | '.join([str(val) for val in keyword.get('values', [])])}\n")

    def _write_table(self, data_out, table):
        headers = []
        data = []
        self._extract_independent_variables(table, headers, data)
        self._write_metadata(data_out, table)

        if self.pack:
            self._write_csv_data(data_out, headers, data, table.dependent_variables)
        else:
            for variable in table.dependent_variables:
                self._write_csv_data(data_out, list(headers), list(data), [variable])
                data_out.write('\n')

    def _write_csv_data(self, output, headers, data, dependent_variables):
        # The qualifier name occupies the first independent column. If there
        # are no independent variables, reserve a separate field for the name.
        offset = 0 if headers else 1
        qualifiers = {}
        for variable in dependent_variables:
            column = len(headers) + offset
            # A repeated qualifier needs its own row, not the next variable's column.
            occurrences = Counter()
            for qualifier in variable.get('qualifiers', []):
                name = qualifier['name']
                if 'units' in qualifier:
                    name += ' [%s]' % qualifier['units']
                row = qualifiers.setdefault((name, occurrences[name]), ['#: ' + name])
                row.extend([''] * (column - len(row)))
                row.append(qualifier['value'])
                occurrences[name] += 1

            self._parse_dependent_variable(variable, headers, data)

        csv_writer = csv.writer(output, delimiter=self.separator, lineterminator='\n')
        csv_writer.writerows(qualifiers.values())
        csv_writer.writerow(headers)
        for i in range(len(data[0])):
            csv_writer.writerow([str(column[i]) for column in data])
