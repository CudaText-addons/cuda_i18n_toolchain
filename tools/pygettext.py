#! /usr/bin/env python3
# -*- coding: utf-8 -*-
"""pygettext -- Python equivalent of xgettext(1).

Extracts translatable strings from Python source code and generates
.pot files compatible with GNU xgettext, using the standard tokenize
module for parsing.

Originally written by Barry Warsaw <barry@python.org>.
Patched by Peter Funk <pf@artcom-gmbh.de> and Juergen Hermann <jh@web.de>.
Reformatted and linted for the CudaText i18n Toolchain plugin by ashed <ashed@ashed.com>.
"""

import ast
import getopt
import glob
import importlib.machinery
import importlib.util
import os
import sys
import time
import token
import tokenize

# ---------------------------------------------------------------------------
# Translation hook (self-testing fallback; fintl overrides it if present)
# ---------------------------------------------------------------------------

try:
    import fintl  # type: ignore[import-not-found]
    _ = fintl.gettext
except ImportError:
    def _(s):
        """Identity translation function used when fintl is unavailable."""
        return s

__version__ = '1.5'

default_keywords = ['_']
DEFAULTKEYWORDS = ', '.join(default_keywords)

EMPTYSTRING = ''

# Escape table and active escape function. Populated by make_escapes().
# Names are underscore-prefixed because they are mutable module-private
# state, not module-level constants.
# pylint: disable=invalid-name
escapes = []     # type: list[str]
escape = None    # type: object
# pylint: enable=invalid-name

# ---------------------------------------------------------------------------
# Usage text (printed by usage()).
# ---------------------------------------------------------------------------

USAGE_TEXT = f"""\
pygettext -- Python equivalent of xgettext(1)

Many systems (Solaris, Linux, Gnu) provide extensive tools that ease the
internationalization of C programs. Most of these tools are independent of
the programming language and can be used from within Python programs.
Martin von Loewis' work[1] helps considerably in this regard.

There's one problem though; xgettext is the program that scans source code
looking for message strings, but it groks only C (or C++). Python
introduces a few wrinkles, such as dual quoting characters, triple quoted
strings, and raw strings. xgettext understands none of this.

Enter pygettext, which uses Python's standard tokenize module to scan
Python source code, generating .pot files identical to what GNU xgettext[2]
generates for C and C++ code. From there, the standard GNU tools can be
used.

A word about marking Python strings as candidates for translation. GNU
xgettext recognizes the following keywords: gettext, dgettext, dcgettext,
and gettext_noop. But those can be a lot of text to include all over your
code. C and C++ have a trick: they use the C preprocessor. Most
internationalized C source includes a #define for gettext() to _() so that
what has to be written in the source is much less. Thus these are both
translatable strings:

    gettext("Translatable String")
    _("Translatable String")

Python of course has no preprocessor so this doesn't work so well. Thus,
pygettext searches only for _() by default, but see the -k/--keyword flag
below for how to augment this.

 [1] https://www.python.org/workshops/1997-10/proceedings/loewis.html
 [2] https://www.gnu.org/software/gettext/gettext.html

NOTE: pygettext attempts to be option and feature compatible with GNU
xgettext where ever possible. However some options are still missing or are
not fully implemented.

Usage: pygettext [options] inputfile ...

Options:

    -a
    --extract-all
        Extract all strings.

    -d name
    --default-domain=name
        Rename the default output file from messages.pot to name.pot.

    -E
    --escape
        Replace non-ASCII characters with octal escape sequences.

    -D
    --docstrings
        Extract module, class, method, and function docstrings.

    -h
    --help
        Print this help message and exit.

    -k word
    --keyword=word
        Keywords to look for in addition to the default set, which are:
        {DEFAULTKEYWORDS}

        You can have multiple -k flags on the command line.

    -K
    --no-default-keywords
        Disable the default set of keywords (see above).

    --no-location
        Do not write filename/lineno location comments.

    -n
    --add-location
        Write filename/lineno location comments (default).

    -o filename
    --output=filename
        Rename the default output file from messages.pot to filename.

    -p dir
    --output-dir=dir
        Output files will be placed in directory dir.

    -S stylename
    --style stylename
        Specify the style for location comments (GNU or Solaris).

    -v
    --verbose
        Print the names of the files being processed.

    -V
    --version
        Print the version of pygettext and exit.

    -w columns
    --width=columns
        Set width of output to columns.

    -x filename
    --exclude-file=filename
        Specify a file that contains strings to exclude.

    -X filename
    --no-docstrings=filename
        Specify a file listing sources whose docstrings must not be
        extracted.

If `inputfile' is -, standard input is read.
"""
# .format(DEFAULTKEYWORDS=DEFAULTKEYWORDS)


# The normal pot-file header. msgmerge and Emacs's po-mode work better if
# it's there.
POT_HEADER = _('''\
# SOME DESCRIPTIVE TITLE.
# Copyright (C) YEAR ORGANIZATION
# FIRST AUTHOR <EMAIL@ADDRESS>, YEAR.
#
msgid ""
msgstr ""
"Project-Id-Version: PACKAGE VERSION\\n"
"POT-Creation-Date: %(time)s\\n"
"PO-Revision-Date: YEAR-MO-DA HO:MI+ZONE\\n"
"Last-Translator: FULL NAME <EMAIL@ADDRESS>\\n"
"Language-Team: LANGUAGE <LL@li.org>\\n"
"MIME-Version: 1.0\\n"
"Content-Type: text/plain; charset=%(charset)s\\n"
"Content-Transfer-Encoding: %(encoding)s\\n"
"Generated-By: pygettext.py %(version)s\\n"

''')


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def usage(code, msg=''):
    """Print usage information to stderr and exit with the given code."""
    print(USAGE_TEXT, file=sys.stderr)
    if msg:
        print(msg, file=sys.stderr)
    sys.exit(code)


def make_escapes(pass_nonascii):
    """Populate the module-level escape table used by normalize().

    When pass_nonascii is True, non-ASCII characters pass through
    unchanged. When it is False, characters outside the 32..126 range
    are escaped as octal sequences.
    """
    global escapes, escape  # pylint: disable=global-statement
    if pass_nonascii:
        mod = 128
        escape = escape_ascii
    else:
        mod = 256
        escape = escape_nonascii
    escapes = [f"\\{i:03o}" for i in range(mod)]
    for i in range(32, 127):
        escapes[i] = chr(i)
    escapes[ord('\\')] = r'\\'
    escapes[ord('\t')] = r'\t'
    escapes[ord('\r')] = r'\r'
    escapes[ord('\n')] = r'\n'
    escapes[ord('\"')] = r'\"'


def escape_ascii(s, _encoding):
    """Pass non-ASCII characters through unchanged (ASCII mode)."""
    return ''.join(escapes[ord(c)] if ord(c) < 128 else c for c in s)


def escape_nonascii(s, encoding):
    """Encode s and replace every byte with an escape sequence."""
    return ''.join(escapes[b] for b in s.encode(encoding))


def is_literal_string(s):
    """Return True if s starts with a string-literal quote or prefix."""
    return s[0] in '\'"' or (s[0] in 'rRuU' and s[1] in '\'"')


def safe_eval(s):
    """Unwrap a Python string literal without exposing builtins."""
    # pylint: disable=eval-used
    return eval(s, {'__builtins__': {}}, {})


def normalize(s, encoding):
    """Convert a Python string into .po file format (C-style escapes)."""
    lines = s.split('\n')
    if len(lines) == 1:
        s = '"' + escape(s, encoding) + '"'
    else:
        if not lines[-1]:
            del lines[-1]
            lines[-1] = lines[-1] + '\n'
        for i, line in enumerate(lines):
            lines[i] = escape(line, encoding)
        lineterm = '\\n"\n"'
        s = '""\n"' + lineterm.join(lines) + '"'
    return s


def contains_any(text, chars):
    """Return True if text contains any of the characters in chars."""
    return 1 in [c in text for c in chars]


def get_files_for_name(name):
    """Return a list of Python files for a filename, module, or directory."""
    if not os.path.exists(name):
        # check for glob chars
        if contains_any(name, "*?[]"):
            files = glob.glob(name)
            result = []
            for filename in files:
                result.extend(get_files_for_name(filename))
            return result

        # try to find module or package
        try:
            spec = importlib.util.find_spec(name)
            name = spec.origin
        except ImportError:
            name = None
        if not name:
            return []

    if os.path.isdir(name):
        # find all python files in directory
        result = []
        # get extension for python source files
        py_ext = importlib.machinery.SOURCE_SUFFIXES[0]
        for root, dirs, files in os.walk(name):
            # don't recurse into CVS directories
            if 'CVS' in dirs:
                dirs.remove('CVS')
            # add all *.py files to list
            result.extend(
                os.path.join(root, f) for f in files
                if os.path.splitext(f)[1] == py_ext
            )
        return result
    if os.path.exists(name):
        # a single file
        return [name]

    return []


# ---------------------------------------------------------------------------
# TokenEater
# ---------------------------------------------------------------------------

class TokenEater:
    """Token-stream consumer that extracts translatable strings."""

    # pylint: disable=too-many-instance-attributes

    def __init__(self, options):
        """Initialize the eater with parsed command-line options."""
        self.__options = options
        self.__messages = {}
        self.__state = self.__waiting
        self.__data = []
        self.__lineno = -1
        self.__freshmodule = 1
        self.__curfile = None
        self.__enclosurecount = 0

    # pylint: disable=too-many-arguments,too-many-positional-arguments
    def __call__(self, ttype, tstring, stup, _etup, _line):
        """Dispatch a tokenize event to the current state handler."""
        self.__state(ttype, tstring, stup[0])

    # pylint: disable=too-many-branches
    def __waiting(self, ttype, tstring, lineno):
        """State handler: waiting for a keyword or a docstring."""
        opts = self.__options
        # Do docstring extractions, if enabled
        if opts.docstrings and not opts.nodocstrings.get(self.__curfile):
            # module docstring?
            if self.__freshmodule:
                if ttype == tokenize.STRING and is_literal_string(tstring):
                    self.__addentry(safe_eval(tstring), lineno, isdocstring=1)
                    self.__freshmodule = 0
                    return
                if ttype in (tokenize.COMMENT, tokenize.NL,
                             tokenize.ENCODING):
                    return
                self.__freshmodule = 0
            # class or func/method docstring?
            if ttype == tokenize.NAME and tstring in ('class', 'def'):
                self.__state = self.__suiteseen
                return
        if ttype == tokenize.NAME and tstring in opts.keywords:
            self.__state = self.__keywordseen
            return
        if ttype == tokenize.STRING:
            maybe_fstring = ast.parse(tstring, mode='eval').body
            if not isinstance(maybe_fstring, ast.JoinedStr):
                return
            for value in filter(
                    lambda node: isinstance(node, ast.FormattedValue),
                    maybe_fstring.values):
                for call in filter(
                        lambda node: isinstance(node, ast.Call),
                        ast.walk(value)):
                    func = call.func
                    if isinstance(func, ast.Name):
                        func_name = func.id
                    elif isinstance(func, ast.Attribute):
                        func_name = func.attr
                    else:
                        continue

                    if func_name not in opts.keywords:
                        continue
                    if len(call.args) != 1:
                        print(_(
                            '*** %(file)s:%(lineno)s: Seen unexpected '
                            'amount of positional arguments in gettext '
                            'call: %(source_segment)s'
                        ) % {
                            'source_segment':
                                ast.get_source_segment(tstring, call)
                                or tstring,
                            'file': self.__curfile,
                            'lineno': lineno
                        }, file=sys.stderr)
                        continue
                    if call.keywords:
                        print(_(
                            '*** %(file)s:%(lineno)s: Seen unexpected '
                            'keyword arguments in gettext call: '
                            '%(source_segment)s'
                        ) % {
                            'source_segment':
                                ast.get_source_segment(tstring, call)
                                or tstring,
                            'file': self.__curfile,
                            'lineno': lineno
                        }, file=sys.stderr)
                        continue
                    arg = call.args[0]
                    if not isinstance(arg, ast.Constant):
                        print(_(
                            '*** %(file)s:%(lineno)s: Seen unexpected '
                            'argument type in gettext call: '
                            '%(source_segment)s'
                        ) % {
                            'source_segment':
                                ast.get_source_segment(tstring, call)
                                or tstring,
                            'file': self.__curfile,
                            'lineno': lineno
                        }, file=sys.stderr)
                        continue
                    if isinstance(arg.value, str):
                        self.__addentry(arg.value, lineno)

    def __suiteseen(self, ttype, tstring, _lineno):
        """State handler: inside a class/def signature, looking for ':'."""
        # skip over any enclosure pairs until we see the colon
        if ttype == tokenize.OP:
            if tstring == ':' and self.__enclosurecount == 0:
                # we see a colon and we're not in an enclosure: end of def
                self.__state = self.__suitedocstring
            elif tstring in '([{':
                self.__enclosurecount += 1
            elif tstring in ')]}':
                self.__enclosurecount -= 1

    def __suitedocstring(self, ttype, tstring, lineno):
        """State handler: expecting a class/def docstring."""
        # ignore any intervening noise
        if ttype == tokenize.STRING and is_literal_string(tstring):
            self.__addentry(safe_eval(tstring), lineno, isdocstring=1)
            self.__state = self.__waiting
        elif ttype not in (tokenize.NEWLINE, tokenize.INDENT,
                           tokenize.COMMENT):
            # there was no class docstring
            self.__state = self.__waiting

    def __keywordseen(self, ttype, tstring, lineno):
        """State handler: keyword name seen, waiting for '('."""
        if ttype == tokenize.OP and tstring == '(':
            self.__data = []
            self.__lineno = lineno
            self.__state = self.__openseen
        else:
            self.__state = self.__waiting

    def __openseen(self, ttype, tstring, _lineno):
        """State handler: inside a _() call, collecting string arguments."""
        if ttype == tokenize.OP and tstring == ')':
            # We've seen the last of the translatable strings. Record the
            # line number of the first line of the strings and update the
            # list of messages seen.
            if self.__data:
                self.__addentry(EMPTYSTRING.join(self.__data))
            self.__state = self.__waiting
        elif ttype == tokenize.STRING and is_literal_string(tstring):
            self.__data.append(safe_eval(tstring))
        elif ttype not in [tokenize.COMMENT, token.INDENT, token.DEDENT,
                           token.NEWLINE, tokenize.NL]:
            # warn if we see anything else than STRING or whitespace
            print(_(
                '*** %(file)s:%(lineno)s: Seen unexpected token '
                '"%(token)s"'
            ) % {
                'token': tstring,
                'file': self.__curfile,
                'lineno': self.__lineno
            }, file=sys.stderr)
            self.__state = self.__waiting

    def __addentry(self, msg, lineno=None, isdocstring=0):
        """Record a new message with its source location."""
        if lineno is None:
            lineno = self.__lineno
        if msg not in self.__options.toexclude:
            entry = (self.__curfile, lineno)
            self.__messages.setdefault(msg, {})[entry] = isdocstring

    def set_filename(self, filename):
        """Mark the start of a new source file."""
        self.__curfile = filename
        self.__freshmodule = 1

    # pylint: disable=too-many-locals
    def write(self, fp):
        """Write all collected messages to the given file object."""
        options = self.__options
        timestamp = time.strftime('%Y-%m-%d %H:%M%z')
        encoding = fp.encoding if fp.encoding else 'UTF-8'
        print(POT_HEADER % {'time': timestamp, 'version': __version__,
                            'charset': encoding,
                            'encoding': '8bit'}, file=fp)
        # Sort the entries. First sort each particular entry's keys, then
        # sort all the entries by their first item.
        reverse = {}
        for k, v in self.__messages.items():
            keys = sorted(v.keys())
            reverse.setdefault(tuple(keys), []).append((k, v))
        rkeys = sorted(reverse.keys())
        for rkey in rkeys:
            rentries = reverse[rkey]
            rentries.sort()
            for k, v in rentries:
                # If the entry was gleaned out of a docstring, add a
                # comment stating so, to aid translators.
                isdocstring = any(v.values())
                # k is the message string, v is a dictionary-set of
                # (filename, lineno) tuples. Sort the entries in v first
                # by filename and then by line number.
                v = sorted(v.keys())
                if not options.writelocations:
                    pass
                # location comments are different b/w Solaris and GNU:
                elif options.locationstyle == options.SOLARIS:
                    for filename, lineno in v:
                        d = {'filename': filename, 'lineno': lineno}
                        print(_(
                            '# File: %(filename)s, line: %(lineno)d') % d,
                            file=fp)
                elif options.locationstyle == options.GNU:
                    # fit as many locations on one line as possible
                    locline = '#:'
                    for filename, lineno in v:
                        d = {'filename': filename, 'lineno': lineno}
                        s = _(' %(filename)s:%(lineno)d') % d
                        if len(locline) + len(s) <= options.width:
                            locline = locline + s
                        else:
                            print(locline, file=fp)
                            locline = "#:" + s
                    if len(locline) > 2:
                        print(locline, file=fp)
                if isdocstring:
                    print('#, docstring', file=fp)
                print('msgid', normalize(k, encoding), file=fp)
                print('msgstr ""\n', file=fp)


# ---------------------------------------------------------------------------
# Command-line options container
# ---------------------------------------------------------------------------

class Options:
    """Container for command-line option values."""

    # pylint: disable=too-few-public-methods,too-many-instance-attributes


    GNU = 1
    SOLARIS = 2

    def __init__(self):
        """Initialize every option with its default value."""
        self.extractall = 0         # note: no effect at the moment
        self.escape = 0
        self.keywords = []
        self.outpath = ''
        self.outfile = 'messages.pot'
        self.writelocations = 1
        self.locationstyle = self.GNU
        self.verbose = 0
        self.width = 78
        self.excludefilename = ''
        self.docstrings = 0
        self.nodocstrings = {}
        self.toexclude = []


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

# pylint: disable=too-many-locals,too-many-branches,too-many-statements
def main():
    """Parse arguments, extract messages, and write the .pot file."""
    global default_keywords  # pylint: disable=global-statement
    try:
        opts, args = getopt.getopt(
            sys.argv[1:],
            'ad:DEhk:Kno:p:S:Vvw:x:X:',
            ['extract-all', 'default-domain=', 'escape', 'help',
             'keyword=', 'no-default-keywords',
             'add-location', 'no-location', 'output=', 'output-dir=',
             'style=', 'verbose', 'version', 'width=', 'exclude-file=',
             'docstrings', 'no-docstrings',
             ])
    except getopt.error as msg:
        usage(1, msg)
        return

    options = Options()
    locations = {'gnu': options.GNU,
                 'solaris': options.SOLARIS,
                 }

    # parse options
    for opt, arg in opts:
        if opt in ('-h', '--help'):
            usage(0)
        elif opt in ('-a', '--extract-all'):
            options.extractall = 1
        elif opt in ('-d', '--default-domain'):
            options.outfile = arg + '.pot'
        elif opt in ('-E', '--escape'):
            options.escape = 1
        elif opt in ('-D', '--docstrings'):
            options.docstrings = 1
        elif opt in ('-k', '--keyword'):
            options.keywords.append(arg)
        elif opt in ('-K', '--no-default-keywords'):
            default_keywords = []
        elif opt in ('-n', '--add-location'):
            options.writelocations = 1
        elif opt in ('--no-location',):
            options.writelocations = 0
        elif opt in ('-S', '--style'):
            options.locationstyle = locations.get(arg.lower())
            if options.locationstyle is None:
                usage(1, _('Invalid value for --style: %s') % arg)
        elif opt in ('-o', '--output'):
            options.outfile = arg
        elif opt in ('-p', '--output-dir'):
            options.outpath = arg
        elif opt in ('-v', '--verbose'):
            options.verbose = 1
        elif opt in ('-V', '--version'):
            print(_('pygettext.py (xgettext for Python) %s') % __version__)
            sys.exit(0)
        elif opt in ('-w', '--width'):
            try:
                options.width = int(arg)
            except ValueError:
                usage(1, _('--width argument must be an integer: %s') % arg)
        elif opt in ('-x', '--exclude-file'):
            options.excludefilename = arg
        elif opt in ('-X', '--no-docstrings'):
            with open(arg, encoding='utf-8') as fp:
                for line in fp:
                    options.nodocstrings[line.rstrip('\n')] = 1

    # calculate escapes
    make_escapes(not options.escape)

    # calculate all keywords
    options.keywords.extend(default_keywords)

    # initialize list of strings to exclude
    if options.excludefilename:
        try:
            with open(options.excludefilename, encoding='utf-8') as fp:
                options.toexclude = fp.readlines()
        except IOError:
            print(_(
                "Can't read --exclude-file: %s") % options.excludefilename,
                file=sys.stderr)
            sys.exit(1)

    # resolve args to module lists
    expanded = []
    for arg in args:
        if arg == '-':
            expanded.append(arg)
        else:
            expanded.extend(get_files_for_name(arg))
    args = expanded

    # slurp through all the files
    eater = TokenEater(options)
    for filename in args:
        if filename == '-':
            if options.verbose:
                print(_('Reading standard input'))
            fp = sys.stdin.buffer
            closep = 0
        else:
            if options.verbose:
                print(_('Working on %s') % filename)
            # pylint: disable=consider-using-with
            fp = open(filename, 'rb')
            closep = 1
        try:
            eater.set_filename(filename)
            try:
                tokens = tokenize.tokenize(fp.readline)
                for _token in tokens:
                    eater(*_token)
            except tokenize.TokenError as e:
                print(f'{e.args[0]}: {filename}, '
                      f'line {e.args[1][0]}, column {e.args[1][1]}',
                      file=sys.stderr)
        finally:
            if closep:
                fp.close()

    # write the output
    if options.outfile == '-':
        fp = sys.stdout
        closep = 0
    else:
        if options.outpath:
            options.outfile = os.path.join(options.outpath, options.outfile)
        # pylint: disable=consider-using-with
        fp = open(options.outfile, 'w', encoding='utf-8')
        closep = 1
    try:
        eater.write(fp)
    finally:
        if closep:
            fp.close()


if __name__ == '__main__':
    main()
