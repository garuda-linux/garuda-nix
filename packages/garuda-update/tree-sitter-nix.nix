# nixpkgs' python3Packages.tree-sitter-grammars.* import tree_sitter_config, which
# needs datamodel-code-generator, marked broken in nixpkgs. Only language() is needed here
{
  buildPythonPackage,
  grammar,
  setuptools,
  symlinkJoin,
  writeTextDir,
}:
let
  version = builtins.head (builtins.split "-" grammar.version);
in
buildPythonPackage {
  pname = "tree-sitter-nix";
  inherit version;
  pyproject = true;
  build-system = [ setuptools ];

  src = symlinkJoin {
    name = "tree-sitter-nix-python-source";
    paths = [
      (writeTextDir "tree_sitter_nix/__init__.py" ''
        from ._binding import language

        __all__ = ["language"]
      '')
      (writeTextDir "tree_sitter_nix/binding.c" ''
        #include <Python.h>

        typedef struct TSLanguage TSLanguage;

        TSLanguage *tree_sitter_nix(void);

        static PyObject *_binding_language(PyObject *self, PyObject *args) {
            return PyLong_FromVoidPtr(tree_sitter_nix());
        }

        static PyMethodDef methods[] = {
            {"language", _binding_language, METH_NOARGS, NULL},
            {NULL, NULL, 0, NULL}
        };

        static struct PyModuleDef module = {
            .m_base = PyModuleDef_HEAD_INIT,
            .m_name = "_binding",
            .m_size = -1,
            .m_methods = methods
        };

        PyMODINIT_FUNC PyInit__binding(void) {
            return PyModule_Create(&module);
        }
      '')
      (writeTextDir "setup.py" ''
        from setuptools import Extension, setup

        setup(
            packages=["tree_sitter_nix"],
            ext_package="tree_sitter_nix",
            ext_modules=[
                Extension(
                    name="_binding",
                    sources=["tree_sitter_nix/binding.c"],
                    extra_objects=["${grammar}/parser"],
                    extra_compile_args=["-std=c11"],
                )
            ],
        )
      '')
      (writeTextDir "pyproject.toml" ''
        [build-system]
        requires = ["setuptools"]
        build-backend = "setuptools.build_meta"

        [project]
        name = "tree_sitter_nix"
        version = "${version}"
      '')
    ];
  };

  pythonImportsCheck = [ "tree_sitter_nix" ];
}
