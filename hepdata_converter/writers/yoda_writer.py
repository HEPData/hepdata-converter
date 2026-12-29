from bisect import bisect_right

from hepdata_converter.common import Option
from hepdata_converter.writers.array_writer import ArrayWriter, ObjectWrapper, ObjectFactory
import yoda, yaml, math, re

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


class _RangeAxis(dict):
    """A converted text axis with the original labels for custom-parser rows."""

    def __init__(self, axis, original):
        super().__init__(axis)
        self.labels = [_axis_label(v['value']) if 'low' not in v else None for v in original['values']]
        # Percentage errors require numeric centers on the working copy.
        ObjectWrapper.is_number_var(self)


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

    def _range_labels(self, dim, edges, cells):
        """Keep numeric bins unless YODA would merge rows or print duplicate edges."""
        axis = self.independent_variable_map[dim]
        active = self.is_number_var(self.dependent_variable)
        labels = [label for label, keep in zip(axis.labels, active) if keep]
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

    def _create_estimate(self):

        if not len(self.yval):
            return None

        if not self.dim:
            # no binning, just the Estimate0D
            rtn = yoda.core.Estimate0D()
            rtn.setVal(self.yval[0])
            self._set_error_breakdown(0, rtn)
            return rtn

        range_dims = [d for d, axis in enumerate(self.independent_variable_map) if isinstance(axis, _RangeAxis)]
        coordinates = []
        # Check whether axis type is continuous (float) or discrete (int, string).
        # Keep track of bin edges and, for continuous axes, of visible bin range.
        isCAxis = [ ]; isIntAxis = [ ]; edges = [ ]; visRange = { }
        for dim_i in range(self.dim):
            # Check all independent values for given "d" irrespective of "y" in the identifier
            vals = self.independent_variable_map[dim_i]['values']
            allUpper = all('high' in vals[i] and isinstance(vals[i]['high'], (int,float)) for i in range(len(vals)))
            allLower = all('low'  in vals[i] and isinstance(vals[i]['low'],  (int,float)) for i in range(len(vals)))
            isCAxis.append( allUpper and allLower )
            allInt = all('value' in vals[i] and ( isinstance(vals[i]['value'], int) or \
                        (isinstance(vals[i]['value'], float) and vals[i]['value'].is_integer())) for i in range(len(vals)))
            isIntAxis.append( allInt )
            # construct edges only from relevant subset for given "y"
            thisaxis = [ ]
            points = []
            for i in range(len(self.yval)):
                if isCAxis[-1]:
                    try:
                        v = float(self.xval[dim_i][i])
                    except ValueError:
                        v = 0.5*(float(vals[i]['high']) + float(vals[i]['low']))
                    m = float(self.xerr_minus[dim_i][i])
                    p = float(self.xerr_plus[dim_i][i])
                    if not math.isfinite(v):
                        continue
                    lo = v - m
                    hi = v + p
                    if dim_i in visRange:
                        visRange[dim_i].append(v)
                    else:
                        visRange[dim_i] = [ v ]
                    if not any([ math.isclose(lo, edge) for edge in thisaxis ]):
                        thisaxis.append(lo)
                    if not any([ math.isclose(hi, edge) for edge in thisaxis ]):
                        thisaxis.append(hi)
                elif isIntAxis[-1]:
                    edge = int(self.xval[dim_i][i])
                    if edge not in thisaxis:
                        thisaxis.append(edge)
                else:
                    v = self.xval[dim_i][i]
                    m = self.xerr_minus[dim_i][i]
                    p = self.xerr_plus[dim_i][i]
                    edge = _axis_label(v, m, p)
                    if edge not in thisaxis:
                        thisaxis.append(edge)
                if range_dims and not isCAxis[-1]:
                    points.append(edge)
            if isCAxis[-1]:
                thisaxis.sort()
                if range_dims:
                    points = [bisect_right(thisaxis, x) for x in visRange[dim_i]]
            if range_dims:
                coordinates.append(points)
            edges.append(thisaxis)

        # A repeated bin on one axis is safe if a sibling separates the rows.
        fallback_labels = {}
        cells = list(zip(*coordinates))
        for dim in range_dims:
            labels = self._range_labels(dim, edges[dim], cells)
            if labels is not None:
                fallback_labels[dim] = labels
                visRange.pop(dim, None)
                edges[dim] = list(dict.fromkeys(labels))
        # make BinnedEstimate
        rtn = self.get_estimate_cls()(*edges)
        # mask potential gaps in binning
        for dim, vals in visRange.items():
            axis = yoda.Axis(edges[dim])
            visibles = set([ axis.index(val) for val in vals ])
            for idx in range(1, axis.numBins()+1):
              if idx not in visibles:
                  rtn.maskSlice(dim, idx)

        # Now construct bin content and set at the correct global index.
        # Keep track of global indices to avoid overwriting estimates.
        global_indices = [ ]
        for i in range(len(self.yval)):

            # Check that number of y values does not exceed number of x values.
            too_many_y_values = False
            for dim_i in range(self.dim):
                if i > len(self.xval[dim_i]) - 1:
                    too_many_y_values = True
            if too_many_y_values:
                break

            edges = [ ]
            for dim_i in range(self.dim):
                v = self.xval[dim_i][i]
                m = self.xerr_minus[dim_i][i]
                p = self.xerr_plus[dim_i][i]
                if dim_i in fallback_labels:
                    edges.append(fallback_labels[dim_i][i])
                elif isCAxis[dim_i]:
                    try:
                        v = float(v)
                    except ValueError:
                        lo = float(self.independent_variable_map[dim_i]['values'][i]['low'])
                        hi = float(self.independent_variable_map[dim_i]['values'][i]['high'])
                        v = 0.5*(hi + lo)
                    if not math.isfinite(v):
                        lo = float(self.independent_variable_map[dim_i]['values'][i]['low'])
                        hi = float(self.independent_variable_map[dim_i]['values'][i]['high'])
                        v = hi - 0.5 if math.isinf(lo) else lo + 0.5
                    edges.append(v)
                elif isIntAxis[dim_i]:
                    edges.append(int(v))
                else:
                    edges.append(_axis_label(v, m, p))
            # calculate global index
            idx = rtn.indexAt(*edges)
            # prevent overwriting of previous Estimates
            if idx not in global_indices:
                global_indices.append(idx)
                # construct Estimate
                y = abs(self.yval[i]) if math.isnan(self.yval[i]) else self.yval[i]
                rtn.bin(idx).setVal(y)
                self._set_error_breakdown(i, rtn.bin(idx))
        del global_indices
        return rtn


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
        options['yoda_keep_qualifiers'] = Option('yoda-keep-qualifiers', 'q', type=bool, default=False,
                                                  required = False, variable_mapping='yoda_keep_qualifiers',
                                                  help='Toggle to keep metadata qualifiers as annotations')
        return options

    def __init__(self, *args, **kwargs):
        super(YODA, self).__init__(*args, **kwargs)
        self.extension = 'yoda'
        self.write_func = yoda.core.writeYODA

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
            if table is not original and any('errors' in v for axis in table.independent_variables
                                             for v in axis['values']):
                for i, axis in enumerate(table.independent_variables):
                    source = original.independent_variables[i]
                    if any('low' in new and 'low' not in old for new, old in zip(axis['values'], source['values'])):
                        table.independent_variables[i] = _RangeAxis(axis, source)
        estimates = []
        if self.hepdata_doi:
            table_doi = 'doi:' + self.hepdata_doi + '/t' + table_num
        else:
            table_doi = ('"'+table.name+'"').encode('unicode_escape')
        f = ObjectFactory(self.class_list, table.independent_variables, table.dependent_variables)
        for idep, estimate in enumerate(f.get_next_object()):
            if estimate is None:
                continue
            rivet_identifier = table_ident + '-x01-y' + str(idep + 1).zfill(2)
            # Allow the standard Rivet identifier to be overridden by a custom value specified in the qualifiers.
            if 'qualifiers' in table.dependent_variables[idep]:
                for qualifier in table.dependent_variables[idep]['qualifiers']:
                    if qualifier['name'] == 'Custom Rivet identifier':
                        rivet_identifier = qualifier['value']
                    elif self.yoda_keep_qualifiers:
                        units = ''
                        if 'units' in qualifier:
                            units = ' [%s]' % qualifier['units']
                        name = qualifier['name'] + units
                        estimate.setAnnotation(name, qualifier['value'])
            rivet_path = '/REF/' + self.rivet_analysis_name + '/' + rivet_identifier
            estimate.setTitle(table_doi)
            estimate.setPath(rivet_path)
            estimate.setAnnotation('IsRef', '1')
            estimates.append(estimate)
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
        self.write_func(estimates, data_out)

class YODAH5(YODA):
    help = 'Writes YODA HDF5 output for table specified by --table parameter, the output should be defined as ' \
           'filepath to output yoda file and must end in .h5'

    def __init__(self, *args, **kwargs):
        super(YODAH5, self).__init__(*args, **kwargs)
        self.extension = 'yoda.h5'
        self.write_func = yoda.core.writeH5
