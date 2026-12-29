import logging
from copy import deepcopy
from math import isclose, isfinite, sqrt
import os
import re
from hepdata_converter.common import Option
from hepdata_converter.writers import Writer
import abc
from hepdata_converter.writers.utils import error_value_processor

logging.basicConfig()
log = logging.getLogger(__name__)

_NUMBER = r'[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?'
_BIN_RANGE = re.compile(rf'\s*({_NUMBER})\s*-\s*({_NUMBER})\s*')


class _SymmetricBin(dict):
    """A range string converted for a ROOT graph with one error per axis."""


def _legacy_bin_ranges(values):
    """Only interpret ranges if every entry on this axis describes a bin."""
    bins = {}
    for i, entry in enumerate(values):
        value = entry.get('value')
        if 'low' in entry and 'high' in entry:
            if not all(isinstance(entry[k], (int, float)) for k in ('low', 'high')):
                return {}
            if isinstance(value, str) and not re.fullmatch(_NUMBER, value.strip()):
                return {}
            continue
        if 'low' in entry or 'high' in entry or not isinstance(value, str):
            return {}
        match = _BIN_RANGE.fullmatch(value)
        if not match:
            return {}
        low, high = map(float, match.groups())
        if not isfinite(high - low) or low >= high:
            return {}
        bins[i] = dict(entry, low=low, high=high)
        del bins[i]['value']
    return bins


def _bin_coordinate(entry, scatter):
    value = entry.get('value')
    if 'low' in entry and 'high' in entry:
        if not scatter:
            return entry['low'], entry['high']
        if 'value' not in entry:
            value = entry['low'] + (entry['high'] - entry['low']) * 0.5
    try:
        # Use the printed scatter coordinate so that repeated "nan" labels compare equal.
        return f'{float(value) or 0.0:.6e}'
    except (TypeError, ValueError, OverflowError):
        return str(value).replace('\n', ' ')


def _disjoint_bins(values, graph_bins=None):
    """Check both the ROOT fill coordinates and the edges written by YODA."""
    intervals = {}
    reconstructed = {}
    for i, entry in enumerate(values):
        low, high = entry.get('low'), entry.get('high')
        if not isinstance(low, (float, int)) or not isinstance(high, (float, int)):
            return False
        try:
            if not low < high or not isfinite(high - low):
                return False
            center = float(entry['value']) if 'value' in entry else low + (high - low) * 0.5
        except (TypeError, ValueError, OverflowError):
            return False
        if not low <= center < high:
            return False
        # ROOT uses the exact half-width only for converted ranges. Even an
        # implicit midpoint in an explicit bin can round far enough to
        # suppress the whole TGraph2DErrors. Keep that mixed axis labelled.
        if graph_bins and i not in graph_bins:
            if 'errors' in entry or abs((center - low) - (high - center)) > 1e-15:
                return False
        # YODA reconstructs edges from the errors, then rounds them for the text file.
        for edge, restored in ((low, center - (center - low)), (high, center + (high - center))):
            # Both reconstructions of a shared edge must agree with each other.
            left, right = reconstructed.get(edge, (edge, edge))
            left, right = min(left, restored), max(right, restored)
            if not isclose(left, right) or f'{edge:.6e}' != f'{restored:.6e}':
                return False
            reconstructed[edge] = (left, right)
        if not float(f'{low:.6e}') <= center < float(f'{high:.6e}'):
            return False
        intervals.setdefault((low, high), []).append(center)
    # ROOT adds 10% on each side of a graph. Check the full padded span
    # so rounding the histogram bin width cannot overflow the axis either.
    if reconstructed:
        xmin, xmax = float(min(reconstructed)), float(max(reconstructed))
        margin = (xmax - xmin) * 0.1
        if not isfinite((xmax + margin) - (xmin - margin)):
            return False
    previous_high = -float('inf')
    for (low, high), centers in sorted(intervals.items()):
        if previous_high > low:
            return False
        # YODA can use either reconstruction of a shared edge. Even a
        # one-ulp shift must not put an explicit point in its neighbor's bin.
        if any(not reconstructed[low][1] <= x < reconstructed[high][0] for x in centers):
            return False
        for left, right in ((previous_high, low), (low, high)):
            if left == right or left == -float('inf'):
                continue
            if isclose(reconstructed[left][1], reconstructed[right][0]) or f'{left:.6e}' == f'{right:.6e}':
                return False
        previous_high = high
    return True


class ObjectWrapper(object, metaclass=abc.ABCMeta):
    accept_alphanumeric = True
    # :core_object: bool if set to false object of this class will be created as an *extra* additionally to the first
    # object of class with ```core_object``` set to True
    core_object = True

    @classmethod
    def is_number_var(cls, *variables):
        is_number_list = []
        for variable in variables:
            for element in variable['values']:
                if 'value' in element and isinstance(element['value'], str):
                    try:
                        element['value'] = float(element['value'])
                        is_number_list.append(True)
                    except ValueError:
                        is_number_list.append(False)
                else:
                    is_number_list.append(True)
        return is_number_list

    @classmethod
    def sanitize_name(cls, name):
        return name.replace(' ', '_').replace('/', '_')

    @classmethod
    def is_value_var(cls, variable):
        return cls._is_attr_variable('value', variable)

    @classmethod
    def is_range_var(cls, variable):
        return cls._is_attr_variable('high', variable) and cls._is_attr_variable('low', variable)

    @classmethod
    def has_errors(cls, variable):
        return cls._is_attr_variable('errors', variable)

    @classmethod
    def _is_attr_variable(cls, attr_name, variable):
        for element in variable['values']:
            if attr_name not in element:
                return False
        return True

    def __init__(self, independent_variable_map, dependent_variable, dependent_variable_index):
        self.xval = []
        self.yval = []
        self.xerr_minus = []
        self.xerr_plus = []
        self.yerr_minus = []
        self.yerr_plus = []
        self.err_breakdown = {}
        self.independent_variables = list(independent_variable_map)
        self.independent_variable_map = independent_variable_map
        self.dependent_variable = dependent_variable
        self.dependent_variable_index = dependent_variable_index

    @classmethod
    def match(cls, independent_variables_map, dependent_variable):
        if not cls.accept_alphanumeric:
            # don't match if any independent or dependent variable values are non-numeric
            for independent_variable in independent_variables_map:
                if False in cls.is_number_var(independent_variable):
                    return False
            if False in cls.is_number_var(dependent_variable):
                return False
        return True

    @classmethod
    def match_and_create(cls, independent_variables_map, dependent_variable, dependent_variable_index):
        if cls.match(independent_variables_map, dependent_variable):
            return cls(independent_variables_map, dependent_variable, dependent_variable_index).create_objects()
        return []

    def calculate_total_errors(self, for_tgraph=False):
        is_number_list = self.is_number_var(self.dependent_variable)
        for independent_variable in self.independent_variable_map:
            xerr_minus = []
            self.xerr_minus.append(xerr_minus)
            xerr_plus = []
            self.xerr_plus.append(xerr_plus)
            xval = []
            self.xval.append(xval)
            ArrayWriter.calculate_total_errors(independent_variable, is_number_list,
                                               xerr_minus, xerr_plus, xval, {}, for_tgraph)
        ArrayWriter.calculate_total_errors(self.dependent_variable, is_number_list,
                                           self.yerr_minus, self.yerr_plus, self.yval, self.err_breakdown)


    @abc.abstractmethod
    def create_objects(self):
        pass


class ObjectFactory(object):
    def __init__(self, class_list, independent_variables, dependent_variables):
        self.class_list = class_list
        self.map = {}
        self.independent_variables = independent_variables
        self.dependent_variables = dependent_variables
        for variable_index in range(len(dependent_variables)):
            self.map[variable_index] = list(independent_variables)

    def get_next_object(self):
        for dependent_variable_index in range(len(self.dependent_variables)):
            auxiliary_object_created = False
            for class_wrapper in self.class_list:
                # if auxiliary object was already created for this variable, don't create more
                # (eg. after creating TH3 (which does not consume variables) don't create TH2 & TH1,
                # but go for best fit of "core" objects eg. TGraph)

                if not class_wrapper.core_object and auxiliary_object_created:
                    continue

                objects = class_wrapper.match_and_create(self.map[dependent_variable_index],
                                                         self.dependent_variables[dependent_variable_index],
                                                         dependent_variable_index)
                if objects and not class_wrapper.core_object:
                    auxiliary_object_created = True

                for obj in objects:
                    yield obj


class ArrayWriter(Writer, metaclass=abc.ABCMeta):
    @staticmethod
    def _prepare_plot_table(table, output_format):
        """Keep legacy range conversion local to ROOT and YODA text exports."""
        axes = table.independent_variables
        updates = [_legacy_bin_ranges(axis['values']) for axis in axes]
        if not any(updates):
            return table

        # An overlap on a different axis can merge two rows after replacing labels.
        result = deepcopy(table)
        coordinates = []
        symmetric = output_format == 'root' and len(axes) == 2
        for axis, bins in zip(axes, updates):
            values = [bins.get(i, entry) for i, entry in enumerate(axis['values'])]
            if any('low' in v or 'high' in v for v in values):
                if not _disjoint_bins(values, bins if symmetric else None):
                    if len(bins) != len(values):
                        return result
                    # This entire axis can stay categorical without changing the other axes.
                    bins.clear()
                    values = axis['values']
            coordinates.append([_bin_coordinate(entry, output_format == 'yoda1') for entry in values])

        # Filling a cell twice would sum measurements in ROOT or discard one in YODA.
        cells = list(zip(*coordinates))
        if len(set(cells)) != len(cells):
            return result
        for axis, bins in zip(result.independent_variables, updates):
            for i, entry in bins.items():
                axis['values'][i] = _SymmetricBin(entry) if symmetric else entry
        return result

    @staticmethod
    def process_error_labels(value):
        """ Process the error labels of a dependent variable 'value' to ensure uniqueness. """

        observed_error_labels = {}
        for error in value.get('errors', []):
            label = error.get('label', 'error')

            if label not in observed_error_labels:
                observed_error_labels[label] = 0
            observed_error_labels[label] += 1

            if observed_error_labels[label] > 1:
                error['label'] = label + '_' + str(observed_error_labels[label])

            # append "_1" to first error label that has a duplicate
            if observed_error_labels[label] == 2:
                for error1 in value.get('errors', []):
                    error1_label = error1.get('label', 'error')
                    if error1_label == label:
                        error1['label'] = label + "_1"
                        break

    @staticmethod
    def calculate_total_errors(variable, is_number_list, min_errs, max_errs, values, err_breakdown={}, for_tgraph=False):
        i_numeric = -1  # bin number excluding non-numeric y values
        for i, entry in enumerate(variable['values']):
            if not is_number_list[i]:
                continue  # skip non-numeric y values
            else:
                i_numeric += 1
            if 'value' in entry:
                values.append(entry['value'])
                if 'errors' in entry:
                    errors_min = 0.0
                    errors_max = 0.0
                    err_breakdown[i_numeric] = {}
                    # process the error labels to ensure uniqueness
                    ArrayWriter.process_error_labels(entry)
                    for error in entry['errors']:
                        label = error.get('label', 'error')
                        err_breakdown[i_numeric][label] = {}
                        if 'asymerror' in error:
                            try:
                                err_minus = error_value_processor(entry['value'], error['asymerror']['minus'])
                                err_plus = error_value_processor(entry['value'], error['asymerror']['plus'])
                                errors_min += pow(min(err_plus, err_minus, 0.0), 2)
                                errors_max += pow(max(err_plus, err_minus, 0.0), 2)
                                err_breakdown[i_numeric][label]['up'] = err_plus # want to maintain directionality of errors
                                err_breakdown[i_numeric][label]['dn'] = err_minus # want to maintain directionality of errors
                            except TypeError:
                                log.error('TypeError encountered when parsing {0} and {1}'.format(
                                    str(error['asymerror']['minus']).encode('utf8', 'replace').decode(),
                                    str(error['asymerror']['plus']).encode('utf8', 'replace').decode()))
                        elif 'symerror' in error:
                            try:
                                err = error_value_processor(entry['value'], error['symerror'])
                                errors_min += pow(err, 2)
                                errors_max += pow(err, 2)
                                err_breakdown[i_numeric][label]['up'] = err
                                err_breakdown[i_numeric][label]['dn'] = -err
                            except TypeError:
                                log.error('TypeError encountered when parsing {0}'.format(
                                    str(error['symerror']).encode('utf8', 'replace').decode())
                                )

                    min_errs.append(sqrt(errors_min))
                    max_errs.append(sqrt(errors_max))
                elif 'low' in entry and 'high' in entry:
                    try:
                        min_errs.append(float(entry['value']) - float(entry['low']))
                        max_errs.append(float(entry['high']) - float(entry['value']))
                    except ValueError:
                        symdiff = 0.5*(float(entry['high']) - float(entry['low']))
                        min_errs.append(symdiff)
                        max_errs.append(symdiff)
                else:
                    min_errs.append(0.0)
                    max_errs.append(0.0)
            else:
                if entry['low'] == float('-inf'):  # underflow bin
                    if for_tgraph:  # zero-width bin centred on upper limit
                        values.append(entry['high'])
                        min_errs.append(0.0)
                        max_errs.append(0.0)
                    else:  # infinite-width bin centred on -inf
                        values.append(entry['low'])
                        min_errs.append(float('inf'))
                        max_errs.append(float('inf'))
                elif entry['high'] == float('inf'):  # overflow bin
                    if for_tgraph:  # zero-width bin centred on lower limit
                        values.append(entry['low'])
                        min_errs.append(0.0)
                        max_errs.append(0.0)
                    else:  # infinite-width bin centred on +inf
                        values.append(entry['high'])
                        min_errs.append(float('inf'))
                        max_errs.append(float('inf'))
                else:
                    half_width = (entry['high'] - entry['low']) * 0.5
                    middle_val = half_width + entry['low']
                    values.append(middle_val)
                    # Avoid spurious asymmetry from a rounded midpoint only for converted ranges.
                    if for_tgraph and isinstance(entry, _SymmetricBin):
                        min_errs.append(half_width)
                        max_errs.append(half_width)
                    else:
                        min_errs.append(middle_val - entry['low'])
                        max_errs.append(entry['high'] - middle_val)


    @classmethod
    def options(cls):
        options = super(ArrayWriter, cls).options()
        options['table'] = Option('table', 't', required=False, variable_mapping='table_id', default=None,
                                  help=('Specifies which table should be exported, if not specified all tables will be exported '
                                        '(in this case output must be a directory, not a file)'))

        return options

    def __init__(self, *args, **kwargs):
        kwargs['single_file_output'] = True
        super(ArrayWriter, self).__init__(*args, **kwargs)
        self.tables = []
        self.extension = None

    @abc.abstractmethod
    def _write_table(self, data_out, table):
        pass

    def _get_tables(self, data_in):
        # get table to work on
        if self.table_id is not None:
            if isinstance(self.table_id, int):
                self.tables.append(data_in.get_table(id=self.table_id))
            else:
                try:
                    tab = data_in.get_table(file=self.table_id)
                except IndexError:
                    tab = data_in.get_table(name=self.table_id)

                self.tables.append(tab)
        else:
            self.tables = data_in.tables

    def _prepare_outputs(self, data_out, outputs):
        if isinstance(data_out, str):
            self.file_emulation = True
            if self.table_id is not None:
                f = open(data_out, 'w')
                outputs.append(f)
            # data_out is a directory
            else:
                # create output dir if it doesn't exist
                self.create_dir(data_out)
                for table in self.tables:
                    outputs.append(open(os.path.join(data_out, table.name.replace(' ','').replace('/','-').replace('$','').replace('\\','') + '.' + self.extension), 'w'))
        # multiple tables - require directory
        elif len(self.tables) > 1 and not isinstance(data_out, str):
            raise ValueError("Multiple tables, output must be a directory")
        else:
            outputs.append(data_out)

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

        self.file_emulation = False
        outputs = []

        self._prepare_outputs(data_out, outputs)

        for i in range(len(self.tables)):
            data_out = outputs[i]
            table = self.tables[i]

            self._write_table(data_out, table)

            if self.file_emulation:
                data_out.close()

    @classmethod
    def _extract_independent_variables(cls, table, headers, data):
        for independent_variable in table.independent_variables:
            name = str(independent_variable['header']['name'])
            if 'units' in independent_variable['header']:
                name += ' [%s]' % independent_variable['header']['units']
            headers.append(name)
            x_data = []
            x_data_low = []
            x_data_high = []
            for value in independent_variable['values']:

                if 'high' in value and 'low' in value:
                    x_data_low.append(value['low'])
                    x_data_high.append(value['high'])
                    if 'value' in value:
                        x_data.append(value['value'])
                    else:
                        x_data.append(0.5*(value['low'] + value['high']))
                else:
                    x_data_low.append(value['value'])
                    x_data_high.append(value['value'])
                    x_data.append(value['value'])

            data.append(x_data)
            if x_data_high != x_data_low:
                data.append(x_data_low)
                data.append(x_data_high)
                header = headers[-1]
                headers.append(header + ' LOW')
                headers.append(header + ' HIGH')

    @classmethod
    def _parse_dependent_variable(cls, dependent_variable, headers, data):
        units = ''
        if 'units' in dependent_variable['header']:
            units = ' [%s]' % dependent_variable['header']['units']
        headers.append(str(dependent_variable['header']['name'] + units))

        # peek at first value and create empty lists
        y_order = []
        y_data = {'values': []}
        y_order.append(y_data['values'])

        for value in dependent_variable['values']:

            # process the error labels to ensure uniqueness
            cls.process_error_labels(value)

            # fill error template for all values
            for error in value.get('errors', []):
                label = error.get('label', 'error')
                if label + '_plus' not in y_data:
                    headers.append(label + ' +')
                    headers.append(label + ' -')
                    plus = []
                    y_data[label + '_plus'] = plus
                    y_order.append(plus)
                    minus = []
                    y_data[label + '_minus'] = minus
                    y_order.append(minus)

        for value in dependent_variable['values']:
            y_data['values'].append(value['value'])
            if 'errors' not in value:
                for key, val in list(y_data.items()):
                    if key != 'values':
                        val.append(0)
            else:
                for key, val in list(y_data.items()):
                    has_error = False
                    for i in range(len(value.get('errors', []))):
                        error = value['errors'][i]
                        label = error.get('label', 'error')

                        if 'symerror' in error:
                            error_plus = error['symerror']
                            if isinstance(error_plus, str):
                                error_plus = error_plus.strip()
                                if len(error_plus) > 1 and error_plus[0] == '-':
                                    error_minus = error_plus[1:]
                                elif error_plus:
                                    error_minus = '-' + error_plus
                                else:
                                    error_minus = error_plus
                            else:  # error_plus is numeric
                                error_minus = -error_plus
                        else:
                            error_plus = error['asymerror']['plus']
                            error_minus = error['asymerror']['minus']

                        if key == label + '_plus':
                            val.append(error_plus)
                            has_error = True
                        elif key == label + '_minus':
                            val.append(error_minus)
                            has_error = True

                    if key != 'values' and not has_error:
                        val.append(0)

        for entry in y_order:
            data.append(entry)
