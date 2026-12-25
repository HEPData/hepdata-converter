# -*- encoding: utf-8 -*-
import os
import hepdata_converter
from hepdata_converter.testsuite import insert_path, insert_paths
from hepdata_converter.testsuite.test_writer import WriterTestSuite
from hepdata_converter.writers.root_writer import TGraph2DErrorsClass
import ROOT

__author__ = 'Michał Szostak'

def walk(tdirectory,
         path=None,
         depth=0):
    '''Walk the directory structure recursively and return its content.
    '''
    dirnames, objectnames = [], []
    for key in list(tdirectory.GetListOfKeys()):
        name = key.GetName()
        classname = key.GetClassName()
        is_directory = classname.startswith('TDirectory')
        if is_directory:
            dirnames.append(name)
        else:
            objectnames.append(name)
    if path:
        dirpath = os.path.join(path, tdirectory.GetName())
    elif not isinstance(tdirectory, ROOT.TFile):
        dirpath = tdirectory.GetName()
    else:
        dirpath = ''
    yield dirpath, dirnames, objectnames
    for dirname in dirnames:
        rdir = tdirectory.GetDirectory(dirname)
        for x in walk(rdir,
                      depth=depth + 1,
                      path=dirpath):
            yield x

class ROOTWriterTestSuite(WriterTestSuite):


    @insert_path('yaml_full')
    @insert_path('root/full.root')
    def test_simple_parse(self, yaml_full_path, full_root_path):
        output_file_path = os.path.join(self.current_tmp, 'datafile.root')
        hepdata_converter.convert(yaml_full_path, output_file_path,
                                  options={'output_format': 'root',
                                           'validator_schema_version': '0.1.0'})

        self.assertNotEqual(os.stat(output_file_path).st_size, 0, 'output root file is empty')

        f = ROOT.TFile.Open(output_file_path)
        f_orig = ROOT.TFile.Open(full_root_path)
        self.assertEqual(list(walk(f)), list(walk(f_orig)))
        f.Close()
        f_orig.Close()

        with open(output_file_path, 'wb') as output:
            hepdata_converter.convert(yaml_full_path, output,
                                      options={'output_format': 'root',
                                               'validator_schema_version': '0.1.0'})

        self.assertNotEqual(os.stat(output_file_path).st_size, 0, 'output root file is empty')

        f = ROOT.TFile.Open(output_file_path)
        f_orig = ROOT.TFile.Open(full_root_path)
        self.assertEqual(list(walk(f)), list(walk(f_orig)))
        for path, dirs, objects in list(walk(f))[1:]:
            for obj in objects:
                o = f.Get('%s/%s' % (path, obj))
                o_orig = f_orig.Get('%s/%s' % (path, obj))
                self.assertEqual(o.__class__, o_orig.__class__)
                if o.__class__.__name__.startswith('TGraph'):
                    self.assertEqual(o.GetN(), o_orig.GetN())
                    for i in range(o.GetN()):
                        self.assertEqual(o.GetX()[i],o_orig.GetX()[i])
                        self.assertEqual(o.GetY()[i],o_orig.GetY()[i])
        f.Close()
        f_orig.Close()

    @insert_path('yaml_full')
    def test_th1_parse(self, yaml_full_path):
        output_file_path = os.path.join(self.current_tmp, 'datafile.root')
        hepdata_converter.convert(yaml_full_path, output_file_path,
                                  options={'output_format': 'root',
                                           'table': 'data2.yaml',
                                           'validator_schema_version': '0.1.0'})
        pass

    @insert_paths('yaml/ins1283183', 'yaml/ins1397637', 'yaml/ins699647', 'yaml/ins1413748')
    def test_parse_all(self, test_submissions):

        for idx, test_submission in enumerate(test_submissions):
            output_file_path = os.path.join(self.current_tmp, 'data-{}.root'.format(idx))
            hepdata_converter.convert(test_submission, output_file_path,
                                      options={'output_format': 'root',
                                               'hepdata_doi': '10.17182/hepdata.12345.v1'})

            self.assertNotEqual(os.stat(output_file_path).st_size, 0, 'output root file is empty')

    @insert_path('yaml_inf')
    def test_parse_with_overflows(self, yaml_inf_path):
        output_file_path = os.path.join(self.current_tmp, 'data-inf.root')
        hepdata_converter.convert(yaml_inf_path, output_file_path,
                                  options={'output_format': 'root'})
        pass

    def test_tgraph2derrors_symmetry_check(self):
        def make_vars(x0_vals, x1_vals, y_vals):
            return (
                [
                    {'header': {'name': 'X'}, 'values': x0_vals},
                    {'header': {'name': 'Y'}, 'values': x1_vals},
                ],
                {'header': {'name': 'Z'}, 'values': y_vals},
            )

        sym_x0 = [
            {'low': 0.1, 'value': 0.2, 'high': 0.3},
            {'low': 1.1, 'value': 1.2, 'high': 1.3},
            {'low': 0.1, 'value': 0.2, 'high': 0.3},
        ]
        sym_x1 = [
            {'low': 0.1, 'value': 0.2, 'high': 0.3},
            {'low': 0.1, 'value': 0.2, 'high': 0.3},
            {'low': 1.1, 'value': 1.2, 'high': 1.3},
        ]
        sym_y = [
            {'value': 1.0, 'errors': [{'symerror': 0.1}]},
            {'value': 2.0, 'errors': [{'asymerror': {'plus': 0.2, 'minus': -0.2}}]},
            {'value': 3.0, 'errors': [{'symerror': 0.3}]},
        ]

        # Symmetric errors (including floating-point rounding differences < 1e-15) create a TGraph2DErrors.
        objs = TGraph2DErrorsClass(*make_vars(sym_x0, sym_x1, sym_y), 0).create_objects()
        self.assertEqual(len(objs), 1)
        self.assertIsInstance(objs[0], ROOT.TGraph2DErrors)
        self.assertEqual(objs[0].GetName(), 'Graph2D_y1')
        self.assertEqual(objs[0].GetN(), 3)

        # Asymmetric y error with |minus| > plus must be rejected.
        asym_y_minus = [
            {'value': 1.0, 'errors': [{'asymerror': {'plus': 0.1, 'minus': -0.5}}]},
            {'value': 2.0, 'errors': [{'symerror': 0.2}]},
            {'value': 3.0, 'errors': [{'symerror': 0.3}]},
        ]
        self.assertEqual(TGraph2DErrorsClass(*make_vars(sym_x0, sym_x1, asym_y_minus), 0).create_objects(), [])

        # Asymmetric y error with plus > |minus| must be rejected.
        asym_y_plus = [
            {'value': 1.0, 'errors': [{'asymerror': {'plus': 0.5, 'minus': -0.1}}]},
            {'value': 2.0, 'errors': [{'symerror': 0.2}]},
            {'value': 3.0, 'errors': [{'symerror': 0.3}]},
        ]
        self.assertEqual(TGraph2DErrorsClass(*make_vars(sym_x0, sym_x1, asym_y_plus), 0).create_objects(), [])

        # Asymmetric x[0] error with xerr_minus > xerr_plus must be rejected.
        asym_x0_minus = [
            {'low': 0.0, 'value': 0.8, 'high': 1.0},
            {'low': 1.1, 'value': 1.2, 'high': 1.3},
            {'low': 0.1, 'value': 0.2, 'high': 0.3},
        ]
        self.assertEqual(TGraph2DErrorsClass(*make_vars(asym_x0_minus, sym_x1, sym_y), 0).create_objects(), [])

        # Asymmetric x[0] error with xerr_plus > xerr_minus must be rejected.
        asym_x0_plus = [
            {'low': 0.0, 'value': 0.2, 'high': 1.0},
            {'low': 1.1, 'value': 1.2, 'high': 1.3},
            {'low': 0.1, 'value': 0.2, 'high': 0.3},
        ]
        self.assertEqual(TGraph2DErrorsClass(*make_vars(asym_x0_plus, sym_x1, sym_y), 0).create_objects(), [])

        # Asymmetric x[1] error with xerr_minus > xerr_plus must be rejected.
        asym_x1_minus = [
            {'low': 0.0, 'value': 0.8, 'high': 1.0},
            {'low': 0.1, 'value': 0.2, 'high': 0.3},
            {'low': 1.1, 'value': 1.2, 'high': 1.3},
        ]
        self.assertEqual(TGraph2DErrorsClass(*make_vars(sym_x0, asym_x1_minus, sym_y), 0).create_objects(), [])

        # Asymmetric x[1] error with xerr_plus > xerr_minus must be rejected.
        asym_x1_plus = [
            {'low': 0.0, 'value': 0.2, 'high': 1.0},
            {'low': 0.1, 'value': 0.2, 'high': 0.3},
            {'low': 1.1, 'value': 1.2, 'high': 1.3},
        ]
        self.assertEqual(TGraph2DErrorsClass(*make_vars(sym_x0, asym_x1_plus, sym_y), 0).create_objects(), [])
