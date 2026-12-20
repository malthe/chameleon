import glob
import os
import re
import sys
from functools import partial
from functools import wraps

import pytest

from chameleon.exc import RenderError
from chameleon.exc import TemplateError
from chameleon.tales import DEFAULT_MARKER


ROOT = os.path.dirname(__file__)


def find_files(ext):
    inputs = os.path.join(ROOT, "inputs")
    outputs = os.path.join(ROOT, "outputs")
    found = []
    for filename in sorted(os.listdir(inputs)):
        name, extension = os.path.splitext(filename)
        if extension != ext:
            continue
        path = os.path.join(inputs, filename)

        # if there's no output file, treat document as static and
        # expect input equal to output
        globbed = tuple(glob.iglob(os.path.join(
            outputs, "{}*{}".format(name.split('-', 1)[0], ext))))

        if not globbed:
            raise RuntimeError("Missing output for: %s." % name)

        for output in globbed:
            name, ext = os.path.splitext(output)
            basename = os.path.basename(name)
            if '-' in basename:
                language = basename.split('-')[1]
            else:
                language = None

            base = len(ROOT) + 1
            found.append((path[base:], output[base:], language))

    return pytest.mark.parametrize("input_path,output_path,language", found)


class Message:
    def __str__(self):
        return "message"


class TestTemplateFile:
    @property
    def _class(self):
        from chameleon.template import BaseTemplateFile

        class TestTemplateFile(BaseTemplateFile):
            cook_count = 0

            def cook(self, body):
                self.cook_count += 1
                self._cooked = True

        return TestTemplateFile

    def _get_temporary_file(self, tmp_path):
        filename = os.path.join(tmp_path, 'template.py')
        assert not os.path.exists(filename)
        f = open(filename, 'w')
        f.flush()
        f.close()
        return filename

    def test_cook_check(self, tmp_path):
        fn = self._get_temporary_file(tmp_path)
        template = self._class(fn)
        template.cook_check()
        assert template.cook_count == 1

    def test_auto_reload(self, tmp_path):
        fn = self._get_temporary_file(tmp_path)

        # set time in past
        os.utime(fn, (0, 0))

        template = self._class(fn, auto_reload=True)
        template.cook_check()

        # a second cook check makes no difference
        template.cook_check()
        assert template.cook_count == 1

        # set current time on file
        os.utime(fn, None)

        # file is reloaded
        template.cook_check()
        assert template.cook_count == 2

    def test_relative_is_expanded_to_cwd(self):
        template = self._class("___does_not_exist___")
        try:
            template.cook_check()
        except OSError as exc:
            assert os.getcwd() == os.path.dirname(exc.filename)
        else:
            pytest.fail("Expected OSError.")


class TestZopePageTemplates:
    @property
    def from_string(self):
        from chameleon.zpt.template import PageTemplate
        return partial(PageTemplate, keep_source=True)

    @property
    def from_file(self):
        from chameleon.zpt.template import PageTemplateFile
        return partial(PageTemplateFile, keep_source=True)

    def template(body):
        def decorator(func):
            @wraps(func)
            def wrapper(self):
                template = self.from_string(body)
                return func(self, template)

            return wrapper
        return decorator

    @pytest.mark.parametrize('inner', [[], [1], [1, 2, 3]])
    def test_nested_repeat_restores_outer_index(self, inner):
        template = self.from_string(
            '<tal:t repeat="item range(2)">'
            '${repeat.item.index}<tal:t repeat="item inner">'
            '${repeat.item.index}</tal:t>${repeat.item.index}'
            '</tal:t>'
        )
        indices = ''.join(map(str, range(len(inner))))
        assert template(inner=inner) == f'0{indices}01{indices}1'

    def test_recursive_repeat_restores_outer_number(self):
        template = self.from_string(
            '<tal:t metal:define-macro="nest" tal:repeat="item seq">'
            '[${repeat.item.number}'
            '<tal:t condition="isinstance(item, list)" define="seq item">'
            '<tal:t metal:use-macro="template.macros[\'nest\']"/>'
            '</tal:t>${repeat.item.number}]</tal:t>'
        )
        assert template(seq=[[0, 1], [], [2]]) == '[1[11][22]1][22][3[11]3]'

    def test_repeat_scope_after_handled_error(self):
        template = self.from_string(
            '<tal:t repeat="i range(2)"><tal:t on-error="string:X">'
            '<tal:t repeat="i range(3)">${1 / 0}</tal:t>'
            '</tal:t>${repeat.i.index}</tal:t>'
        )
        assert template() == 'X0X1'

    def test_repeat_siblings_keep_last_item(self):
        template = self.from_string(
            '<tal:t repeat="i range(3)"/><tal:t repeat="i range(2)"/>'
            '${repeat.i.index}'
        )
        assert template() == '1'

    def test_custom_repeat_callable(self):
        template = self.from_string('<tal:t repeat="i range(2)">${i}</tal:t>')
        assert template(repeat=lambda key, seq: (iter(seq), len(seq))) == '01'

    def test_repeat_scope_after_failed_include(self):
        failed = self.from_string(
            '<tal:t repeat="i range(3)">${1 / 0}</tal:t>'
        )

        class Optional:
            def include(self, *args):
                try:
                    failed.include(*args)
                except ZeroDivisionError:
                    pass

        template = self.from_string(
            '<metal:t use-macro="optional"/>'
            '<tal:t repeat="i range(2)"/>${repeat.i.index}'
        )
        assert template(optional=Optional()) == '1'

    def test_syntax_error_in_strict_mode(self):
        from chameleon.exc import ExpressionError

        with pytest.raises(ExpressionError):
            self.from_string(
                """<tal:block replace='bad /// ' />""",
                strict=True
            )

    def test_case_on_same_element_as_switch_raises_language_error(self):
        from chameleon.exc import LanguageError

        with pytest.raises(LanguageError) as excinfo:
            self.from_string(
                '''<span tal:switch="1" tal:case="1">text</span>''',
                strict=True
            )

        assert "same element" in str(excinfo.value)

    def test_unknown_expression_type_raises_expression_error(self):
        from chameleon.exc import ExpressionError

        with pytest.raises(ExpressionError) as excinfo:
            self.from_string(
                '''<div tal:content="nocall: some_var">text</div>''',
                strict=True
            )

        assert "Unknown expression type: 'nocall'." in str(excinfo.value)

    def test_syntax_error_in_non_strict_mode(self):
        from chameleon.exc import ExpressionError

        body = """<tal:block replace='bad /// ' />"""
        template = self.from_string(body, strict=False)

        try:
            template()
        except ExpressionError as exc:
            assert body[exc.offset:].startswith('bad ///')
        else:
            pytest.fail("Expected exception")

    def test_exists_error_leak(self):
        body = '''\
        <?xml version="1.0"?>
        <root>
        <one tal:condition="exists: var_does_not_exists" />
        <two tal:attributes="my_attr dict()['key-does-not-exist']" />
        </root>'''
        template = self.from_string(body, strict=False)
        try:
            template()
        except RenderError as exc:
            assert 'var_does_not_exists' not in str(exc)
        else:
            pytest.fail("Expected exception")

    def test_sys_exc_info_is_clear_after_pipe(self):
        body = (
            '<div tal:content="y|nothing"></div><span tal:content="error()" />'
        )
        template = self.from_string(body, strict=False)

        got = template.render(error=sys.exc_info)
        assert '<span>(None, None, None)</span>' in got

    def test_render_macro_include_subtemplate_containing_error(self):
        macro_inner = self.from_string(
            '''<two tal:attributes="my_attr dict()['key-does-not-exist']" />'''
        )
        macro_wrap = self.from_string(
            '''<one tal:content="macro_inner()" />''')
        template = self.from_string(
            '''
            <tal:defs define="translate string:">
              <span i18n:translate="">foo</span>
              <metal:macro use-macro="macro" />
            </tal:defs>
            ''')
        try:
            template(macro=macro_wrap, macro_inner=macro_inner)
        except RenderError as exc:
            assert isinstance(exc, KeyError)
            assert ''''key-does-not-exist'

 - Expression: "dict()['key-does-not-exist']"
 - Filename:   <string>
 - Location:   (line 1: col 29)
 - Expression: "macro_inner()"
 - Filename:   <string>
 - Location:   (line 1: col 18)
 - Expression: "macro"
 - Filename:   <string>
 - Location:   (line 4: col 38)
''' in str(exc)
        else:
            pytest.fail("Expected exception")

    def test_render_error_macro_include(self):
        body = """<metal:block use-macro='"bad"' />"""
        template = self.from_string(body, strict=False)

        try:
            template()
        except RenderError as exc:
            assert isinstance(exc, AttributeError)
            assert 'bad' in str(exc)
        else:
            pytest.fail("Expected exception")

    @pytest.mark.parametrize(
        "body,s", [
            ("<tal:dummy attributes=\"dummy 'dummy'\" />", 'dummy'),
            ("<tal:dummy i18n:attributes=\"foo, bar\" />", 'foo'),
            ("<tal:dummy repeat=\"key,value mydict.items()\">", 'key,value'),
            ('''<tal:dummy><p i18n:translate="mymsgid">
            <span i18n:name="repeat"/><span i18n:name="repeat"/>
            </p></tal:dummy>''', 'repeat'),
            ('''<tal:dummy>
            <span i18n:name="not_in_translation"/>
            </tal:dummy>''', 'not_in_translation')
        ]
    )
    def test_errors(self, body, s):
        try:
            self.from_string(body)
        except TemplateError as exc:
            assert body[exc.offset:].startswith(s)
        else:
            pytest.fail("Expected exception.")

    def test_encoded(self):
        filename = '074-encoded-template.pt'
        with open(os.path.join(ROOT, 'inputs', filename), 'rb') as f:
            body = f.read()

        self.from_string(body)

    def test_utf8_encoded(self):
        filename = '073-utf8-encoded.pt'
        with open(os.path.join(ROOT, 'inputs', filename), 'rb') as f:
            body = f.read()

        self.from_string(body)

    def test_recursion_error(self):
        template = self.from_string(
            '<div metal:define-macro="main" '
            'metal:use-macro="template.macros.main" />'
        )
        with pytest.raises(RecursionError):
            template()
        try:
            template()
        except RecursionError as exc:
            assert not isinstance(exc, RenderError)

    def test_unicode_decode_error(self):
        template = self.from_file(
            os.path.join(ROOT, 'inputs', 'greeting.pt')
        )

        string = native = "the artist formerly known as ƤŗíƞĆě"
        try:
            string = string.decode('utf-8')
        except AttributeError:
            pass

        class name:
            @staticmethod
            def __html__():
                # This raises a decoding exception
                string.encode('utf-8').decode('ascii')

                pytest.fail("Expected exception raised.")

        try:
            template(name=name)
        except UnicodeDecodeError as exc:
            formatted = str(exc)

            # There's a marker under the expression that has the
            # unicode decode error
            assert '^^^^^' in formatted
            assert native in formatted
        else:
            pytest.fail("expected error")

    def test_package_name_cook_check(self):
        template = self.from_file(
            "__init__.py",
            package_name="setuptools",
            auto_reload=True
        )
        assert template.cook_check()
        assert not template.cook_check()

    def test_custom_encoding_for_str_or_bytes_in_content(self):
        string = '<div>Тест${text}</div>'
        try:
            string = string.decode('utf-8')
        except AttributeError:
            pass

        template = self.from_string(string, encoding="windows-1251")

        text = 'Тест'

        try:
            text = text.decode('utf-8')
        except AttributeError:
            pass

        rendered = template(text=text.encode('windows-1251'))

        assert rendered == string.replace('${text}', text)

    def test_custom_encoding_for_str_or_bytes_in_attributes(self):
        string = '<img tal="Тест${text}" />'
        try:
            string = string.decode('utf-8')
        except AttributeError:
            pass

        template = self.from_string(string, encoding="windows-1251")

        text = 'Тест'

        try:
            text = text.decode('utf-8')
        except AttributeError:
            pass

        rendered = template(text=text.encode('windows-1251'))

        assert rendered == string.replace('${text}', text)

    def test_null_translate_function(self):
        template = self.from_string('${test}', translate=None)
        rendered = template(test=object())
        assert 'object' in rendered

    def test_on_error_handler(self):
        exc = []
        handler = exc.append
        template = self.from_string(
            '<tal:block on-error="string:error">${test}</tal:block>',
            on_error_handler=handler
        )
        template()
        assert len(exc) == 1
        assert exc[0].__class__.__name__ == "NameError"

    def test_object_substitution_coerce_to_str(self):
        template = self.from_string('${test}', translate=None)

        class dummy:
            def __repr__(inst):
                pytest.fail("call not expected")

            def __str__(inst):
                return '<dummy>'

        rendered = template(test=dummy())
        assert rendered == '&lt;dummy&gt;'

    def test_repr(self):
        template = self.from_file(
            os.path.join(ROOT, 'inputs', 'hello_world.pt')
        )
        assert template.filename in repr(template)

    def test_underscore_variable(self):
        template = self.from_string(
            "<div tal:define=\"_dummy 'foo'\">${_dummy}</div>"
        )
        assert template(), "<div>foo</div>"

    def test_trim_attribute_space(self):
        document = '''<div
                  class="document"
                  id="test"
                  tal:attributes="class string:${default} test"
            />'''

        result1 = self.from_string(
            document)()

        result2 = self.from_string(
            document, trim_attribute_space=True)()

        assert result1.count(" ") == 49
        assert result2.count(" ") == 4
        assert " />" in result1
        assert " />" in result2

    def test_exception(self):
        from traceback import format_exception_only

        template = self.from_string(
            "<div tal:define=\"dummy foo\">${dummy}</div>"
        )
        try:
            template()
        except Exception as exc:
            assert RenderError in type(exc).__bases__
            formatted = str(exc)
            assert 'NameError:' not in formatted
            assert 'foo' in formatted
            assert '(line 1: col 23)' in formatted

            formatted_exc = "\n".join(format_exception_only(type(exc), exc))
            assert 'NameError: foo' in formatted_exc
        else:
            pytest.fail("expected error")

    def test_create_formatted_exception(self):
        from chameleon.utils import create_formatted_exception

        exc = create_formatted_exception(NameError('foo'), NameError, str)
        assert exc.args == ('foo', )

        class MyNameError(NameError):
            def __init__(self, boo):
                NameError.__init__(self, boo)
                self.bar = boo

        exc = create_formatted_exception(MyNameError('foo'), MyNameError, str)
        assert exc.args == ('foo', )
        assert exc.bar == 'foo'

    def test_create_formatted_exception_no_subclass(self):
        from chameleon.utils import create_formatted_exception

        class DifficultMetaClass(type):
            def __init__(self, class_name, bases, namespace):
                if not bases == (BaseException, ):
                    raise TypeError(bases)

        Difficult = DifficultMetaClass(
            'Difficult', (BaseException, ), {'args': ()})

        exc = create_formatted_exception(Difficult(), Difficult, str)
        assert exc.args == ()

    def test_create_formatted_exception_unicode_error(self):
        from chameleon.utils import create_formatted_exception

        try:
            "æøå".encode("utf-8").decode("ascii")
        except UnicodeDecodeError as exc:
            inner = exc

        from chameleon.exc import ExceptionFormatter
        exc = create_formatted_exception(inner, type(inner), str)

        error = "expression", 1, 1, "", exc
        formatter = ExceptionFormatter([error], {}, {}, repr)
        exc = create_formatted_exception(
            NameError('abc'), NameError, formatter
        )

        formatted = str(exc)
        assert formatted.startswith(type(inner).__name__)

    def test_error_handler_makes_safe_copy(self):
        calls = []

        class TestException(Exception):
            def __init__(self, *args, **kwargs):
                calls.append((args, kwargs))

        def _render(stream, econtext, rcontext, **kw):
            exc = TestException('foo', bar='baz')
            rcontext['__error__'] = ('expression', 1, 42, 'test.pt', exc),
            raise exc

        template = self.from_string("")
        template._render = _render
        try:
            template()
        except TestException as exc:
            assert calls == [(('foo', ), {'bar': 'baz'})]
            formatted = str(exc)
            assert 'TestException' in formatted
            assert '"expression"' in formatted
            assert '(line 1: col 42)' in formatted
        else:
            pytest.fail("unexpected error")

    def test_on_error_does_not_handle_recursion_error(self):
        template = self.from_string(
            '<metal:m define-macro="m">'
            '<div tal:on-error="string:error">'
            '<div metal:use-macro="macros[\'m\']" />'
            '</div>'
            '</metal:m>'
        )
        with pytest.raises(RecursionError):
            template()

    def test_on_error_keeps_static_attributes(self):
        template = self.from_string(
            '<p a="1" tal:on-error="string:E" tal:attributes="x"></p>'
        )
        assert template() == '<p a="1">E</p>'

    def test_on_error_keeps_static_attributes_with_explicit_names(self):
        template = self.from_string(
            '<p a="1" tal:on-error="string:E" tal:attributes="a; v 1"></p>'
        )
        assert template() == '<p a="1">E</p>'

    def test_double_underscore_variable(self):
        from chameleon.exc import TranslationError
        with pytest.raises(TranslationError):
            self.from_string(
                "<div tal:define=\"__dummy 'foo'\">${__dummy}</div>"
            )

    def test_disable_comment_interpolation(self):
        template = self.from_string(
            '<!-- ${"Hello world"} -->',
            enable_comment_interpolation=False
        )
        assert template() == '<!-- ${"Hello world"} -->'

    def test_compiler_internals_are_disallowed(self):
        from chameleon.compiler import COMPILER_INTERNALS_OR_DISALLOWED
        from chameleon.exc import TranslationError

        for name in COMPILER_INTERNALS_OR_DISALLOWED:
            body = "<d tal:define=\"{} 'foo'\">${{{}}}</d>".format(name, name)
            with pytest.raises(TranslationError):
                self.from_string(body)

    def test_simple_translate_mapping(self):
        template = self.from_string(
            '<div i18n:translate="">'
            '<span i18n:name="name">foo</span>'
            '</div>')

        assert template() == '<div><span>foo</span></div>'

    def test_translate_is_not_an_internal(self):
        macro = self.from_string('<span i18n:translate="">bar</span>')
        template = self.from_string(
            '''
            <tal:defs define="translate string:">
              <span i18n:translate="">foo</span>
              <metal:macro use-macro="macro" />
            </tal:defs>
            ''')

        result = template(macro=macro)
        assert 'foo' in result
        assert 'foo' in result

    def test_default_marker(self):
        template = self.from_string('<span tal:replace="id(default)" />')
        assert template() == str(id(DEFAULT_MARKER)), template.source

    def test_boolean_attributes(self):
        template = self.from_string(
            "\n".join((
                '<input type="input" tal:attributes="checked False" />',
                '<input type="input" tal:attributes="checked True" />',
                '<input type="input" tal:attributes="checked None" />',
                '<input type="input" tal:attributes="checked \'\'" />',
                '<input type="input" tal:attributes="checked default" />',
                '<input type="input" tal:attributes="dynamic_true" />',
                '<input type="input" tal:attributes="dynamic_false" />',
                '<input type="input" tal:attributes="checked dynamic_marker" />',  # noqa: E501 line too long
                '<input type="input" checked="${dynamic_marker}" />',
                '<input type="input" checked="${True}" />',
                '<input type="input" checked="${False}" />',
                '<input type="input" checked="${[]}" />',
                '<input type="input" checked="checked" tal:attributes="checked default" />',  # noqa: E501 line too long

            ))
        )
        rendered = template(
            dynamic_true={"checked": True},
            dynamic_false={"checked": False},
            dynamic_marker=template.default_marker.value,
        )
        assert rendered == \
            "\n".join((
                '<input type="input" />',
                '<input type="input" checked="checked" />',
                '<input type="input" />',
                '<input type="input" />',
                '<input type="input" />',
                '<input type="input" checked="checked" />',
                '<input type="input" />',
                '<input type="input" />',
                '<input type="input" />',
                '<input type="input" checked="checked" />',
                '<input type="input" />',
                '<input type="input" />',
                '<input type="input" checked="checked" />',
            )), \
            "Output mismatch\n" + template.source

    def test_default_debug_flag(self):
        from chameleon.config import DEBUG_MODE
        template = self.from_file(
            os.path.join(ROOT, 'inputs', 'hello_world.pt'),
        )
        assert template.debug == DEBUG_MODE
        assert 'debug' not in template.__dict__

    def test_debug_flag_on_string(self):
        from chameleon.loader import ModuleLoader

        with open(os.path.join(ROOT, 'inputs', 'hello_world.pt')) as f:
            source = f.read()

        template = self.from_string(source, debug=True)

        assert template.debug
        assert isinstance(template.loader, ModuleLoader)

    def test_debug_flag_on_file(self):
        from chameleon.loader import ModuleLoader
        template = self.from_file(
            os.path.join(ROOT, 'inputs', 'hello_world.pt'),
            debug=True,
        )
        assert template.debug
        assert isinstance(template.loader, ModuleLoader)

    def test_code_block_binds_exception_name(self):
        template = self.from_string(
            '<?python\n'
            'try:\n'
            '    1 / 0\n'
            'except ZeroDivisionError as error:\n'
            '    message = str(error)\n'
            '?>${message} ${error}'
        )
        # The name is unbound again after the handler.
        assert template(error='data') == 'division by zero data'

    def test_code_block_exception_name_that_is_bound_already(self):
        # A handler unbinds its name. The name is read from the template
        # scope after the handler ran, and is the earlier binding if it
        # did not.
        source = (
            '<?python\n'
            '%s\n'
            'try:\n'
            '    %s\n'
            'except ZeroDivisionError as error:\n'
            '    seen = type(error).__name__\n'
            '?>${seen} ${getattr(error, "__name__", error)}'
        )
        for statement in (
            'class error: pass',
            'def error(): pass',
            'async def error(): pass',
            'import os as error',
        ):
            name = 'os' if 'import' in statement else 'error'
            template = self.from_string(source % (statement, '1 / 0'))
            assert template(seen='-', error='data') == (
                'ZeroDivisionError data'
            ), statement
            with pytest.raises(NameError):
                template(seen='-')
            template = self.from_string(source % (statement, 'pass'))
            assert template(seen='-', error='data') == '- ' + name, statement

    def test_code_block_names_are_not_bound_in_another_macro(self):
        # A macro is a function of its own.
        source = (
            '<div metal:define-macro="first"><?python\n'
            '%s\n'
            '?>${thing.__name__}</div>'
            '<div metal:define-macro="second">${thing}</div>'
            '<div metal:use-macro="template.macros[\'first\']" />'
            '<div metal:use-macro="template.macros[\'second\']" />'
            '${thing}'
        )
        for statement, name in (
            ('class thing: pass', 'thing'),
            ('def thing(): pass', 'thing'),
            ('async def thing(): pass', 'thing'),
            ('import os as thing', 'os'),
        ):
            template = self.from_string(source % statement)
            # Each macro is rendered where it is defined, and once more
            # where it is used.
            assert template(thing='data') == (
                2 * ('<div>%s</div><div>data</div>' % name) + 'data'
            ), statement

    def test_code_block_names_are_not_bound_after_a_fill(self):
        # A fill is a function of its own, which sees the names bound
        # before it.
        source = (
            '<div metal:define-macro="main">'
            '<span metal:define-slot="content" /></div>'
            '<?python\ndef before(): return "before"\n?>'
            '<div metal:use-macro="template.macros[\'main\']">'
            '<b metal:fill-slot="content"><?python\n'
            '%s\n'
            '?>${thing.__name__} ${before()}</b></div>'
            '${thing} ${before()}'
        )
        for statement, name in (
            ('class thing: pass', 'thing'),
            ('def thing(): pass', 'thing'),
            ('async def thing(): pass', 'thing'),
            ('import os as thing', 'os'),
        ):
            template = self.from_string(source % statement)
            assert template(thing='data') == (
                '<div><span /></div>'
                '<div><b>%s before</b></div>'
                'data before' % name
            ), statement

    def test_code_block_function_names_are_its_own(self):
        # The parameters of a function and the names its body binds
        # are read from the template scope again after it.
        source = (
            '<?python\n'
            '%s outer(a, *args, k=1, **kwargs):\n'
            '    %s inner(b): pass\n'
            '    class cls: pass\n'
            '    import os as mod\n'
            '    return (a, inner, cls, mod)\n'
            '?>${a} ${args} ${k} ${kwargs} ${b} ${inner} ${cls} ${mod} '
            '${outer.__name__}'
        )
        data = {
            name: name.upper() for name in
            ('a', 'args', 'k', 'kwargs', 'b', 'inner', 'cls', 'mod')
        }
        for keyword in ('def', 'async def'):
            template = self.from_string(source % (keyword, keyword))
            assert template(**data) == (
                'A ARGS K KWARGS B INNER CLS MOD outer'
            ), keyword

        # A name bound before the function stays bound after it.
        template = self.from_string(
            '<?python\n'
            'def a(): return 1\n'
            'def f(a): return a\n'
            '?>${a()} ${f(2)}'
        )
        assert template(a='data') == '1 2'

    def test_code_block_binds_class_name(self):
        template = self.from_string(
            '<?python\n'
            'class Greeter:\n'
            '    def greet(self, name):\n'
            '        return "Hello, " + name\n'
            '?>${Greeter().greet("world")}'
        )
        assert template() == 'Hello, world'

    def test_code_block_name_is_bound_after_its_header(self):
        # The type of a handler, and the bases and decorators of a
        # class or a function, are evaluated before the name is bound.
        template = self.from_string(
            '<?python\n'
            'try:\n'
            '    1 / 0\n'
            'except error as error:\n'
            '    caught = type(error).__name__\n'
            '?>${caught}'
        )
        assert template(error=ZeroDivisionError) == 'ZeroDivisionError'

        template = self.from_string(
            '<?python\n'
            '@Base\n'
            'class Base(Base, metaclass=Base.meta):\n'
            '    pass\n'
            '?>${Base.__mro__[1].__name__}'
        )

        class Base:
            meta = type

            def __new__(cls, decorated=None):
                return decorated

        assert template(Base=Base) == 'Base'

        template = self.from_string(
            '<?python\n'
            '@fetch\n'
            'async def fetch():\n'
            '    return 1\n'
            '?>${fetch.__name__}'
        )
        assert template(fetch=lambda function: function) == 'fetch'

        template = self.from_string(
            '<?python\n'
            '@seen.append\n'
            'async def fetch(first=fetch, *, second=fetch) -> fetch:\n'
            '    return first\n'
            '?>${seen[0].__defaults__[0]} ${seen[0].__kwdefaults__["second"]}'
        )
        assert template(fetch=42, seen=[]) == '42 42'

    def test_code_block_binds_async_function_name(self):
        template = self.from_string(
            '<?python\n'
            'async def fetch():\n'
            '    return 1\n'
            '?>${fetch.__name__}'
        )
        assert template() == 'fetch'

    def test_code_block_binds_match_captures(self):
        template = self.from_string(
            '<?python\n'
            'match value:\n'
            '    case [first, *rest] if first > 0:\n'
            '        total = first + len(rest)\n'
            '    case {"key": item, **others}:\n'
            '        total = item\n'
            '    case str() as text:\n'
            '        total = text\n'
            '?>${total} ${first | "-"} ${item | "-"} ${text}'
        )
        assert template(value=[1, 2, 3], text='data') == '3 1 - data'
        assert template(value={'key': 5}, text='data') == '5 - 5 data'
        assert template(value='abc', text='data') == 'abc - - abc'

    def test_tag_mismatch(self):
        from chameleon.exc import ParseError

        try:
            self.from_string("""
            <div metal:use-macro="layout">
            <div metal:fill-slot="name"></dav>
            </div>
            """)
        except ParseError as exc:
            assert "</dav>" in str(exc)
        else:
            pytest.fail("Expected error.")

    def test_f_strings(self):
        from math import pi
        from math import sin
        template = self.from_string('${f"sin({a}) is {sin(a):.3}"}')
        rendered = template(sin=sin, a=pi)
        assert 'sin(3.141592653589793) is 1.22e-16' == rendered

    def test_default_argument_named_like_its_parameter(self):
        template = self.from_string('${(lambda a=a: a)()}')
        assert template(a=1) == '1'

        template = self.from_string('${(lambda *, a=a: a)()}')
        assert template(a=1) == '1'

        template = self.from_string(
            '<?python\n'
            'def f(a=a, *, b=b):\n'
            '    return a + b\n'
            '?>${f()}'
        )
        assert template(a=1, b=2) == '3'

    def test_default_argument_reads_enclosing_parameter(self):
        template = self.from_string(
            '${(lambda a: (lambda b=a: b)())(1)}'
        )
        assert template() == '1'

    def test_windows_line_endings(self):
        template = self.from_string('<span id="span_id"\r\n'
                                    '      class="foo"\r\n'
                                    '      tal:content="string:bar"/>')
        assert template() == '<span id="span_id"\n      class="foo">bar</span>'

    def test_fill_slot_renders_where_the_slot_is(self):
        # The slot is inside a translation name in the macro: the fill
        # belongs there, not where the macro is used.
        template = self.from_string(
            '<metal:m define-macro="m">'
            '<span i18n:translate="">A '
            '<i i18n:name="name"><metal:s define-slot="s">default</metal:s>'
            '</i> B</span>'
            '</metal:m>'
            '<div metal:use-macro="macros[\'m\']">'
            '<b metal:fill-slot="s">fill</b>'
            '</div>'
        )
        assert template().endswith('<span>A <i><b>fill</b></i> B</span>')

    def test_fill_slot_defined_in_translation_name(self):
        # A fill defined inside a translation name writes to the
        # stream of the slot it ends up in, also once the translation
        # it was defined in is done.
        template = self.from_string(
            '<metal:m define-macro="m1">M1</metal:m>'
            '<metal:m define-macro="m2">'
            '[<metal:s define-slot="s">default</metal:s>]'
            '</metal:m>'
            '<p i18n:translate="">text <b i18n:name="name">'
            '<u metal:use-macro="macros[\'m1\']">'
            '<i metal:fill-slot="s">fill</i></u></b></p>'
            '<u metal:use-macro="macros[\'m2\']" />'
        )
        assert template().endswith('<p>text <b>M1</b></p>[<i>fill</i>]')

    def test_digest(self):
        # Make sure ``digest`` doesn't error out when ``filename`` is something
        # other than a simple string
        data = '<html></html>'
        template = self.from_string(data)
        template.filename = None
        assert template.digest(data, [])

        template.filename = ''
        assert template.digest(data, [])

    @find_files(".pt")
    def test_pt_files(self, input_path, output_path, language):
        from chameleon.zpt.template import PageTemplateFile

        class Literal:
            def __init__(self, s):
                self.s = s

            def __html__(self):
                return self.s

            def __str__(self):
                raise RuntimeError(
                    "%r is a literal." % self.s)

        from chameleon.loader import TemplateLoader

        # TODO: Should take the path from the input path?
        loader = TemplateLoader(os.path.join(ROOT, "inputs"))

        self.execute(
            input_path,
            output_path,
            language,
            PageTemplateFile,
            literal=Literal("<div>Hello world!</div>"),
            content="<div>Hello world!</div>",
            message=Message(),
            load=loader.bind(PageTemplateFile),
        )

    @find_files(".txt")
    def test_txt_files(self, input_path, output_path, language):
        from chameleon.zpt.template import PageTextTemplateFile
        self.execute(input_path, output_path, language, PageTextTemplateFile)

    def execute(self, input_path, output_path, language, factory, **kwargs):
        # Make friendly title so we can locate the generated
        # source when debugging
        self.shortDescription = lambda: input_path

        # When input path contains the string 'implicit-i18n', we
        # enable "implicit translation".
        implicit_i18n = 'implicit-i18n' in input_path
        implicit_i18n_attrs = ("alt", "title") if implicit_i18n else ()

        enable_data_attributes = 'data-attributes' in input_path

        template = factory(
            os.path.join(ROOT, input_path),
            keep_source=True,
            strict=False,
            implicit_i18n_translate=implicit_i18n,
            implicit_i18n_attributes=implicit_i18n_attrs,
            enable_data_attributes=enable_data_attributes,
        )

        params = kwargs.copy()
        params.update({
            'translate': self.translate,
            'target_language': language,
        })

        template.cook_check()

        try:
            got = template.render(**params)
        except BaseException:
            import traceback
            e = traceback.format_exc()
            pytest.fail("{}\n\n    Example source:\n\n{}".format(
                e,
                "\n".join(
                    ["%#03.d%s" % (lineno + 1, line and " " + line or "")
                     for (lineno, line) in enumerate(template.source.split(
                        '\n'))])))

        if isinstance(got, bytes):
            got = got.decode('utf-8')

        from doctest import OutputChecker
        checker = OutputChecker()

        output_filename = os.path.join(ROOT, output_path)
        with open(output_filename, 'rb') as f:
            output = f.read()

        from chameleon.utils import detect_encoding
        from chameleon.utils import read_xml_encoding

        if template.content_type == 'text/xml':
            encoding = read_xml_encoding(output) or \
                template.default_encoding
        else:
            content_type, encoding = detect_encoding(
                output, template.default_encoding)

        # Newline normalization across platforms
        want = '\n'.join(output.decode(encoding).splitlines())
        got = '\n'.join(got.splitlines())

        if checker.check_output(want, got, 0) is False:
            from doctest import Example
            example = Example(input_path, want)
            diff = checker.output_difference(
                example, got, 0)
            source = template.source
            pytest.fail("({}) - \n{}\n\nCode:\n{}".format(
                input_path, diff.rstrip('\n'),
                source))

    @staticmethod
    def translate(msgid, domain=None, mapping=None, context=None,
                  target_language=None, default=None):
        if default is None:
            default = str(msgid)

        if isinstance(msgid, Message):
            default = "Message"

        if mapping:
            default = re.sub(r'\${([a-z_]+)}', r'%(\1)s', default) % \
                mapping

        if target_language is None:
            return default

        if domain is None:
            with_domain = ""
        else:
            with_domain = " with domain '%s'" % domain

        if context is None:
            with_context = ""
        else:
            with_context = ", context '%s'" % context

        stripped = default.rstrip('\n ')
        return "{} ('{}' translation into '{}'{}{}){}".format(
            stripped, msgid, target_language, with_domain, with_context,
            default[len(stripped):]
        )
