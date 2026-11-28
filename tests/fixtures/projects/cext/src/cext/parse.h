/* The function _native.c parses its argument with: Python's. The tests of an extension above
   the baseline write `#define PARSE strtol` here, glibc's. */
#define PARSE PyOS_strtol
