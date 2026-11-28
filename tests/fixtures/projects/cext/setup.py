from setuptools import Extension, setup

# depends: parse.h, which _native.c includes, goes into the sdist uv builds the wheel from
setup(ext_modules=[Extension("cext._native", ["src/cext/_native.c"], depends=["src/cext/parse.h"])])
