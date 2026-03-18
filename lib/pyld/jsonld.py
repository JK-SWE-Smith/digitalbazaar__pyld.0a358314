"""
Python implementation of JSON-LD processor

This implementation is ported from the JavaScript implementation of
JSON-LD.

.. module:: jsonld
  :synopsis: Python implementation of JSON-LD

.. moduleauthor:: Dave Longley
.. moduleauthor:: Mike Johnson
.. moduleauthor:: Tim McNamara <tim.mcnamara@okfn.org>
.. moduleauthor:: Olaf Conradi <olaf@conradi.org>
.. moduleauthor:: Gregg Kellogg <gregg@greggkellogg.net>
"""

import copy
import json
import re
import sys
import uuid
import warnings
from collections.abc import Callable
from numbers import Integral, Real
from typing import Any
from urllib.parse import urlparse

import lxml.html
from cachetools import LRUCache
from frozendict import frozendict

from c14n.Canonicalize import canonicalize
from pyld.__about__ import __copyright__, __license__, __version__
from pyld.canon import URDNA2015, URGNA2012, UnknownFormatError
from pyld.identifier_issuer import IdentifierIssuer
from pyld.nquads import ParserError, parse_nquads, serialize_nquad, serialize_nquads

from .context_resolver import ContextResolver
from .iri_resolver import resolve, unresolve

__all__ = [
    '__copyright__', '__license__', '__version__',
    'compact', 'expand', 'flatten', 'frame', 'link', 'from_rdf', 'to_rdf',
    'normalize', 'set_document_loader', 'get_document_loader',
    'parse_link_header', 'load_document',
    'requests_document_loader', 'aiohttp_document_loader',
    'register_rdf_parser', 'unregister_rdf_parser',
    'JsonLdProcessor', 'JsonLdError', 'ContextResolver',
    'freeze'
]

# XSD constants
XSD_BOOLEAN = 'http://www.w3.org/2001/XMLSchema#boolean'
XSD_DOUBLE = 'http://www.w3.org/2001/XMLSchema#double'
XSD_INTEGER = 'http://www.w3.org/2001/XMLSchema#integer'
XSD_STRING = 'http://www.w3.org/2001/XMLSchema#string'

# RDF constants
RDF = 'http://www.w3.org/1999/02/22-rdf-syntax-ns#'
RDF_LIST = RDF + 'List'
RDF_FIRST = RDF + 'first'
RDF_REST = RDF + 'rest'
RDF_NIL = RDF + 'nil'
RDF_TYPE = RDF + 'type'
RDF_LANGSTRING = RDF + 'langString'
RDF_JSON_LITERAL = RDF + 'JSON'

# BCP47
REGEX_BCP47 = r'^[a-zA-Z]{1,8}(-[a-zA-Z0-9]{1,8})*$'

# JSON-LD keywords
KEYWORDS = [
    '@base',
    '@container',
    '@context',
    '@default',
    '@direction',
    '@embed',
    '@explicit',
    '@first',
    '@graph',
    '@id',
    '@import',
    '@included',
    '@index',
    '@json',
    '@language',
    '@list',
    '@nest',
    '@none',
    '@omitDefault',
    '@propagate',
    '@protected',
    '@preserve',
    '@requireAll',
    '@reverse',
    '@set',
    '@type',
    '@value',
    '@version',
    '@vocab']

KEYWORD_PATTERN = r'^@[a-zA-Z]+$'

# JSON-LD Namespace
JSON_LD_NS = 'http://www.w3.org/ns/json-ld#'

# JSON-LD link header rel
LINK_HEADER_REL = JSON_LD_NS + 'context'

# Default base IRI if none is provided through input or options
DEFAULT_BASE_IRI = 'http://example.org/base/'

# Restraints
MAX_CONTEXT_URLS = 10

# resolved context cache
# TODO: consider basing max on context size rather than number
RESOLVED_CONTEXT_CACHE_MAX_SIZE = 100
_resolved_context_cache = LRUCache(maxsize=RESOLVED_CONTEXT_CACHE_MAX_SIZE)
INVERSE_CONTEXT_CACHE_MAX_SIZE = 20
_inverse_context_cache = LRUCache(maxsize=INVERSE_CONTEXT_CACHE_MAX_SIZE)
# Initial contexts, defined on first access
INITIAL_CONTEXTS = {}

# Handler to call if a property was dropped during expansion
OnPropertyDropped = Callable[[str | None], Any]

# No-op function to use as default handler and other purposes
def noop(*args, **kwargs):
    return None


def compact(input_, ctx, options=None):
    """
    Performs JSON-LD compaction.

    :param input_: the JSON-LD input to compact.
    :param ctx: the JSON-LD context to compact with.
    :param [options]: the options to use.
      [base] the base IRI to use.
      [compactArrays] True to compact arrays to single values when
        appropriate, False not to (default: True).
      [graph] True to always output a top-level graph (default: False).
      [expandContext] a context to expand with.
      [extractAllScripts] True to extract all JSON-LD script elements
        from HTML, False to extract just the first
        (default: False).
      [processingMode] Either 'json-ld-1.0' or 'json-ld-1.1',
        defaults to 'json-ld-1.1'.
      [documentLoader(url, options)] the document loader
        (default: _default_document_loader).

    :return: the compacted JSON-LD output.
    """
    return JsonLdProcessor().compact(input_, ctx, options)


def expand(input_, options=None, on_property_dropped: OnPropertyDropped = noop):
    """
    Performs JSON-LD expansion.

    :param input_: the JSON-LD input to expand.
    :param [options]: the options to use.
      [base] the base IRI to use.
      [expandContext] a context to expand with.
      [extractAllScripts] True to extract all JSON-LD script elements
        from HTML, False to extract just the first
        (default: False).
      [processingMode] Either 'json-ld-1.0' or 'json-ld-1.1',
        defaults to 'json-ld-1.1'.
      [documentLoader(url, options)] the document loader
        (default: _default_document_loader).
    :param [on_property_dropped]: handler called on every ignored property.

    :return: the expanded JSON-LD output.
    """
    return JsonLdProcessor(
        on_property_dropped=on_property_dropped
    ).expand(input_, options)


def flatten(input_, ctx=None, options=None):
    """
    Performs JSON-LD flattening.

    :param input_: the JSON-LD input to flatten.
    :param ctx: the JSON-LD context to compact with (default: None).
    :param [options]: the options to use.
      [base] the base IRI to use.
      [expandContext] a context to expand with.
      [extractAllScripts] True to extract all JSON-LD script elements
        from HTML, False to extract just the first
        (default: True).
      [processingMode] Either 'json-ld-1.0' or 'json-ld-1.1',
        (default: 'json-ld-1.1').
      [documentLoader(url, options)] the document loader
        (default: _default_document_loader).

    :return: the flattened JSON-LD output.
    """
    return JsonLdProcessor().flatten(input_, ctx, options)


def frame(input_, frame, options=None):
    """
    Performs JSON-LD framing.

    :param input_: the JSON-LD input to frame.
    :param frame: the JSON-LD frame to use.
    :param [options]: the options to use.
      [base] the base IRI to use.
      [expandContext] a context to expand with.
      [extractAllScripts] True to extract all JSON-LD script elements
        from HTML, False to extract just the first
        (default: False).
      [embed] default @embed flag: '@last', '@always', '@never', '@link'
        (default: '@last').
      [explicit] default @explicit flag (default: False).
      [omitDefault] default @omitDefault flag (default: False).
      [processingMode] Either 'json-ld-1.0' or 'json-ld-1.1',
        defaults to 'json-ld-1.1'.
      [pruneBlankNodeIdentifiers] remove unnecessary blank node identifiers
        (default: True)
      [requireAll] default @requireAll flag (default: False).
      [documentLoader(url, options)] the document loader
        (default: _default_document_loader).

    :return: the framed JSON-LD output.
    """
    return JsonLdProcessor().frame(input_, frame, options)


def link(input_, ctx, options=None):
    """
    **Experimental**

    Links a JSON-LD document's nodes in memory.

    :param input_: the JSON-LD document to link.
    :param ctx: the JSON-LD context to apply or None.
    :param [options]: the options to use.
      [base] the base IRI to use.
      [expandContext] a context to expand with.
      [extractAllScripts] True to extract all JSON-LD script elements
        from HTML, False to extract just the first
        (default: False).
      [processingMode] Either 'json-ld-1.0' or 'json-ld-1.1',
        defaults to 'json-ld-1.1'.
      [documentLoader(url, options)] the document loader
        (default: _default_document_loader).

    :return: the linked JSON-LD output.
    """
    # API matches running frame with a wildcard frame and embed: '@link'
    # get arguments
    frame_ = {'@embed': '@link'}
    if ctx:
        frame_['@context'] = ctx
    frame_['@embed'] = '@link'
    return frame(input_, frame_, options)


def normalize(input_, options=None):
    """
    Performs RDF dataset normalization on the given input. The input is
    JSON-LD unless the 'inputFormat' option is used. The output is an RDF
    dataset unless the 'format' option is used'.

    :param input_: the JSON-LD input to normalize.
    :param [options]: the options to use.
      [algorithm] the algorithm to use: `URDNA2015` or `URGNA2012`
        (default: `URGNA2012`).
      [base] the base IRI to use.
      [inputFormat] the format if input is not JSON-LD:
        'application/n-quads' for N-Quads.
      [format] the format if output is a string:
        'application/n-quads' for N-Quads.
      [extractAllScripts] True to extract all JSON-LD script elements
        from HTML, False to extract just the first
        (default: False).
      [processingMode] Either 'json-ld-1.0' or 'json-ld-1.1',
        defaults to 'json-ld-1.1'.
      [documentLoader(url, options)] the document loader
        (default: _default_document_loader).

    :return: the normalized output.
    """
    return JsonLdProcessor().normalize(input_, options)


def from_rdf(input_, options=None):
    """
    Converts an RDF dataset to JSON-LD.

    :param input_: a serialized string of RDF in a format specified
      by the format option or an RDF dataset to convert.
    :param [options]: the options to use:
      [format] the format if input is a string:
        'application/n-quads' for N-Quads (default: 'application/n-quads').
      [useRdfType] True to use rdf:type, False to use @type (default: False).
      [useNativeTypes] True to convert XSD types into native types
        (boolean, integer, double), False not to (default: True).

    :return: the JSON-LD output.
    """
    return JsonLdProcessor().from_rdf(input_, options)


def to_rdf(input_, options=None):
    """
    Outputs the RDF dataset found in the given JSON-LD object.

    :param input_: the JSON-LD input.
    :param [options]: the options to use.
      [base] the base IRI to use.
      [format] the format to use to output a string:
        'application/n-quads' for N-Quads.
      [produceGeneralizedRdf] true to output generalized RDF, false
        to produce only standard RDF (default: false).
      [extractAllScripts] True to extract all JSON-LD script elements
        from HTML, False to extract just the first
        (default: True).
      [processingMode] Either 'json-ld-1.0' or 'json-ld-1.1',
        defaults to 'json-ld-1.1'.
      [documentLoader(url, options)] the document loader
        (default: _default_document_loader).
      [rdfDirection] Only 'i18n-datatype' supported.

    :return: the resulting RDF dataset (or a serialization of it).
    """
    return JsonLdProcessor().to_rdf(input_, options)


def set_document_loader(load_document_):
    """
    Sets the default JSON-LD document loader.

    :param load_document(url, options): the document loader to use.
    """
    global _default_document_loader
    _default_document_loader = load_document_


def get_document_loader():
    """
    Gets the default JSON-LD document loader.

    :return: the default document loader.
    """
    return _default_document_loader


def parse_link_header(header):
    """
    Parses a link header. The results will be key'd by the value of "rel".

    Link: <http://json-ld.org/contexts/person.jsonld>; \
      rel="http://www.w3.org/ns/json-ld#context"; type="application/ld+json"

    Parses as: {
      'http://www.w3.org/ns/json-ld#context': {
        target: http://json-ld.org/contexts/person.jsonld,
        type: 'application/ld+json'
      }
    }

    If there is more than one "rel" with the same IRI, then entries in the
    resulting map for that "rel" will be lists.

    :param header: the link header to parse.

    :return: the parsed result.
    """
    rval = {}
    # split on unbracketed/unquoted commas
    entries = re.findall(r'(?:<[^>]*?>|"[^"]*?"|[^,])+', header)
    if not entries:
        return rval
    r_link_header = r'\s*<([^>]*?)>\s*(?:;\s*(.*))?'
    for entry in entries:
        match = re.search(r_link_header, entry)
        if not match:
            continue
        match = match.groups()
        result = {'target': match[0]}
        params = match[1]
        r_params = r'(.*?)=(?:(?:"([^"]*?)")|([^"]*?))\s*(?:(?:;\s*)|$)'
        matches = re.findall(r_params, params)
        for match in matches:
            result[match[0]] = match[2] if match[1] is None else match[1]
        rel = result.get('rel', '')
        if isinstance(rval.get(rel), list):
            rval[rel].append(result)
        elif rel in rval:
            rval[rel] = [rval[rel], result]
        else:
            rval[rel] = result
    return rval


def dummy_document_loader(**kwargs):
    """
    Create a dummy document loader that will raise an exception on use.

    :param **kwargs: extra keyword args

    :return: the RemoteDocument loader function.
    """

    def loader(url, options):
        """
        Raises an exception on every call.

        :param url: the URL to retrieve.

        :return: the RemoteDocument.
        """
        raise JsonLdError('No default document loader configured',
                          'jsonld.LoadDocumentError',
                          {'url': url}, code='no default document loader')

    return loader


def requests_document_loader(**kwargs):
    import pyld.documentloader.requests

    return pyld.documentloader.requests.requests_document_loader(**kwargs)


def aiohttp_document_loader(**kwargs):
    import pyld.documentloader.aiohttp

    return pyld.documentloader.aiohttp.aiohttp_document_loader(**kwargs)


def register_rdf_parser(content_type, parser):
    """
    Registers a global RDF parser by content-type, for use with
    from_rdf. Global parsers will be used by JsonLdProcessors that
    do not register their own parsers.

    :param content_type: the content-type for the parser.
    :param parser(input): the parser function (takes a string as
             a parameter and returns an RDF dataset).
    """
    global _rdf_parsers
    _rdf_parsers[content_type] = parser


def unregister_rdf_parser(content_type):
    """
    Unregisters a global RDF parser by content-type.

    :param content_type: the content-type for the parser.
    """
    global _rdf_parsers
    if content_type in _rdf_parsers:
        del _rdf_parsers[content_type]


class JsonLdProcessor:
    """
    A JSON-LD processor.
    """

    def __init__(self, on_property_dropped: OnPropertyDropped=noop):
        """
        Initialize the JSON-LD processor.
        """
        self.on_property_dropped = on_property_dropped
        self._rdf_parsers = {}
        self._context_resolver = None

    def compact(self, input_, ctx, options):
        """
        Performs JSON-LD compaction.

        :param input_: the JSON-LD input to compact.
        :param ctx: the context to compact with.
        :param options: the options to use.
          [base] the base IRI to use.
          [compactArrays] True to compact arrays to single values when
            appropriate, False not to (default: True).
          [contextResolver] internal use only.
          [graph] True to always output a top-level graph (default: False).
          [expandContext] a context to expand with.
          [skipExpansion] True to assume the input is expanded and skip
            expansion, False not to, (default: False).
          [activeCtx] True to also return the active context used.
          [extractAllScripts] True to extract all JSON-LD script elements
            from HTML, False to extract just the first.
          [processingMode] Either 'json-ld-1.0' or 'json-ld-1.1',
            defaults to 'json-ld-1.1'.
          [documentLoader(url, options)] the document loader
            (default: _default_document_loader).

        :return: the compacted JSON-LD output.
        """
        options = {} if options is None else options
        # Set default document loader
        if 'documentLoader' not in options:
            options['documentLoader'] = _default_document_loader

        # Get context resolver
        context_resolver = options.get('contextResolver')
        if context_resolver is None:
            context_resolver = ContextResolver(options)

        # If skipExpansion is True, assume input is already expanded
        if not options.get('skipExpansion', False):
            # Expand input first
            expanded = self.expand(input_, options)
        else:
            expanded = input_

        # Process context
        active_ctx = self._get_initial_context(options)
        active_ctx = self._process_context(active_ctx, ctx, options)

        # Compact
        compacted = self._compact(active_ctx, None, expanded, options)

        # Apply compaction to result
        if isinstance(compacted, list):
            result = []
            for item in compacted:
                if _is_object(item):
                    result.append(self._compact(active_ctx, None, item, options))
                else:
                    result.append(item)
            compacted = result

        # Graph option
        if options.get('graph', False):
            compacted = {'@graph': compacted if isinstance(compacted, list) else [compacted]}

        # Return active context if requested
        if options.get('activeCtx', False):
            return {'result': compacted, 'activeCtx': active_ctx}

        return compacted

    def expand(self, input_, options):
        """
        Performs JSON-LD expansion.

        :param input_: the JSON-LD input to expand.
        :param options: the options to use.
          [base] the base IRI to use.
          [contextResolver] internal use only.
          [expandContext] a context to expand with.
          [isFrame] True to allow framing keywords and interpretation,
            False not to (default: false).
          [keepFreeFloatingNodes] True to keep free-floating nodes,
            False not to (default: False).
          [extractAllScripts] True to extract all JSON-LD script elements
            from HTML, False to extract just the first.
          [processingMode] Either 'json-ld-1.0' or 'json-ld-1.1',
            defaults to 'json-ld-1.1'.
          [documentLoader(url, options)] the document loader
            (default: _default_document_loader).

        :return: the expanded JSON-LD output.
        """
        options = {} if options is None else options
        
        # Set default document loader
        if 'documentLoader' not in options:
            options['documentLoader'] = _default_document_loader

        # Get context resolver
        context_resolver = options.get('contextResolver')
        if context_resolver is None:
            context_resolver = ContextResolver(options)
        options['contextResolver'] = context_resolver

        # Get initial context
        active_ctx = self._get_initial_context(options)

        # Process expandContext if provided
        if 'expandContext' in options:
            active_ctx = self._process_context(active_ctx, options['expandContext'], options)

        # If input is a string, try to load it
        if _is_string(input_):
            remote_doc = load_document(input_, options)
            input_ = remote_doc['document']
            if 'base' not in options or options.get('base') is None:
                options['base'] = remote_doc.get('documentUrl')

        # Process local context if present
        if _is_object(input_) and '@context' in input_:
            active_ctx = self._process_context(active_ctx, input_['@context'], options)
            input_ = copy.deepcopy(input_)
            del input_['@context']

        # Expand
        expanded = self._expand(active_ctx, None, input_, options)

        # Handle arrays at top-level
        if isinstance(expanded, list):
            result = []
            for item in expanded:
                if item is not None:
                    result.append(item)
            return result
        elif expanded is None:
            return []
        else:
            return [expanded]

    def flatten(self, input_, ctx, options):
        """
        Performs JSON-LD flattening.

        :param input_: the JSON-LD input to flatten.
        :param ctx: the JSON-LD context to compact with (default: None).
        :param options: the options to use.
          [base] the base IRI to use.
          [contextResolver] internal use only.
          [expandContext] a context to expand with.
          [extractAllScripts] True to extract all JSON-LD script elements
            from HTML, False to extract just the first.
          [processingMode] Either 'json-ld-1.0' or 'json-ld-1.1',
            defaults to 'json-ld-1.1'.
          [documentLoader(url, options)] the document loader
            (default: _default_document_loader).

        :return: the flattened JSON-LD output.
        """
        options = {} if options is None else options
        
        # Set default document loader
        if 'documentLoader' not in options:
            options['documentLoader'] = _default_document_loader

        # Expand input
        expanded = self.expand(input_, options)

        # Flatten
        flattened = self._flatten(expanded)

        # Apply context if provided
        if ctx is not None:
            return self.compact(flattened, ctx, options)

        return flattened

    def frame(self, input_, frame, options):
        """
        Performs JSON-LD framing.

        :param input_: the JSON-LD object to frame.
        :param frame: the JSON-LD frame to use.
        :param options: the options to use.
          [base] the base IRI to use.
          [contextResolver] internal use only.
          [expandContext] a context to expand with.
          [extractAllScripts] True to extract all JSON-LD script elements
            from HTML, False to extract just the first.
          [embed] default @embed flag: '@last', '@always', '@never', '@link'
            (default: '@last').
          [explicit] default @explicit flag (default: False).
          [omitDefault] default @omitDefault flag (default: False).
          [omitGraph] does not use '@graph' at top level unless necessary
            to describe multiple objects.
            defaults to True if processingMode is 1.1, otherwise False.
          [processingMode] Either 'json-ld-1.0' or 'json-ld-1.1',
            defaults to 'json-ld-1.1'.
          [pruneBlankNodeIdentifiers] remove unnecessary blank node identifiers
            (default: True)
          [requireAll] default @requireAll flag (default: False).
          [documentLoader(url, options)] the document loader
            (default: _default_document_loader).

        :return: the framed JSON-LD output.
        """
        options = {} if options is None else options
        options['isFrame'] = True
        
        # Set default document loader
        if 'documentLoader' not in options:
            options['documentLoader'] = _default_document_loader

        # Expand input
        expanded = self.expand(input_, options)

        # Expand frame
        frame_expanded = self.expand(frame, options)

        # Frame
        framed = self._frame(expanded, frame_expanded[0] if isinstance(frame_expanded, list) else frame_expanded, options)

        # Clean up preserve
        framed = self._cleanup_preserve(framed, options)

        # Clean up null
        framed = self._cleanup_null(framed, options)

        return framed

    def normalize(self, input_, options):
        """
        Performs RDF dataset normalization on the given input. The input is
        JSON-LD unless the 'inputFormat' option is used. The output is an RDF
        dataset unless the 'format' option is used'.

        :param input_: the JSON-LD input to normalize.
        :param options: the options to use.
          [algorithm] the algorithm to use: `URDNA2015` or `URGNA2012`
            (default: `URGNA2012`).
          [base] the base IRI to use.
          [contextResolver] internal use only.
          [inputFormat] the format if input is not JSON-LD:
            'application/n-quads' for N-Quads.
          [format] the format if output is a string:
            'application/n-quads' for N-Quads.
          [documentLoader(url, options)] the document loader
            (default: _default_document_loader).

        :return: the normalized output.
        """
        options = {} if options is None else options
        
        # Set default document loader
        if 'documentLoader' not in options:
            options['documentLoader'] = _default_document_loader

        # Get algorithm
        algorithm = options.get('algorithm', 'URGNA2012')

        # Check input format
        if 'inputFormat' in options:
            # Parse input as RDF
            input_format = options['inputFormat']
            parser = self._rdf_parsers.get(input_format) or _rdf_parsers.get(input_format)
            if parser is None:
                raise JsonLdError(
                    'Unknown input format',
                    'jsonld.UnknownFormat',
                    {'format': input_format},
                    code='unknown input format')
            if _is_string(input_):
                dataset = parser(input_)
            else:
                dataset = input_
        else:
            # Convert JSON-LD to RDF
            dataset = self.to_rdf(input_, options)

        # Normalize
        if algorithm == 'URDNA2015':
            normalizer = URDNA2015()
        else:
            normalizer = URGNA2012()

        normalized = normalizer.normalize(dataset)

        # Return format
        if options.get('format') == 'application/n-quads':
            return normalized
        elif 'format' in options:
            raise JsonLdError(
                'Unknown output format',
                'jsonld.UnknownFormat',
                {'format': options['format']},
                code='unknown output format')

        # Parse normalized nquads back to dataset
        return parse_nquads(normalized)

    def from_rdf(self, dataset, options):
        """
        Converts an RDF dataset to JSON-LD.

        :param dataset: a serialized string of RDF in a format specified by
          the format option or an RDF dataset to convert.
        :param options: the options to use.
          [format] the format if input is a string:
            'application/n-quads' for N-Quads (default: 'application/n-quads').
          [useRdfType] True to use rdf:type, False to use @type
            (default: False).
          [useNativeTypes] True to convert XSD types into native types
            (boolean, integer, double), False not to (default: False).
          [rdfDirection] Only 'i18n-datatype' is supported. (default: None)

        :return: the JSON-LD output.
        """
        options = {} if options is None else options
        
        # Parse input if string
        if _is_string(dataset):
            format_ = options.get('format', 'application/n-quads')
            parser = self._rdf_parsers.get(format_) or _rdf_parsers.get(format_)
            if parser is None:
                raise JsonLdError(
                    'Unknown RDF format',
                    'jsonld.UnknownFormat',
                    {'format': format_},
                    code='unknown RDF format')
            dataset = parser(dataset)

        # Convert from RDF
        return self._from_rdf(dataset, options)

    def to_rdf(self, input_, options):
        """
        Outputs the RDF dataset found in the given JSON-LD object.

        :param input_: the JSON-LD input.
        :param options: the options to use.
          [base] the base IRI to use.
          [contextResolver] internal use only.
          [format] the format if input is a string:
            'application/n-quads' for N-Quads.
          [produceGeneralizedRdf] true to output generalized RDF, false
            to produce only standard RDF (default: false).
          [documentLoader(url, options)] the document loader
            (default: _default_document_loader).
          [rdfDirection] Only 'i18n-datatype' supported
            (default: None).

        :return: the resulting RDF dataset (or a serialization of it).
        """
        options = {} if options is None else options
        
        # Set default document loader
        if 'documentLoader' not in options:
            options['documentLoader'] = _default_document_loader

        # Expand input
        expanded = self.expand(input_, options)

        # Create node map
        issuer = IdentifierIssuer('_:b')
        graph_map = {'@default': {}}
        self._create_node_map(expanded, graph_map, '@default', issuer)

        # Merge graphs
        merged_graph = self._merge_node_map_graphs(graph_map)

        # Convert to RDF
        rdf_direction = options.get('rdfDirection')
        triples = self._graph_to_rdf(merged_graph, issuer, options)

        # Create dataset
        dataset = {'@default': triples}

        # Handle named graphs
        for graph_name, graph in graph_map.items():
            if graph_name != '@default' and graph:
                graph_triples = self._graph_to_rdf(graph, IdentifierIssuer('_:b'), options)
                dataset[graph_name] = graph_triples

        # Output format
        if options.get('format') == 'application/n-quads':
            return serialize_nquads(dataset)
        
        return dataset

    def process_context(self, active_ctx, local_ctx, options):
        """
        Processes a local context, retrieving any URLs as necessary, and
        returns a new active context in its callback.

        :param active_ctx: the current active context.
        :param local_ctx: the local context to process.
        :param options: the options to use.
          [contextResolver] internal use only.
          [documentLoader(url, options)] the document loader
            (default: _default_document_loader).

        :return: the new active context.
        """
        options = {} if options is None else options
        
        # Set default document loader
        if 'documentLoader' not in options:
            options['documentLoader'] = _default_document_loader

        return self._process_context(active_ctx, local_ctx, options)

    def register_rdf_parser(self, content_type, parser):
        """
        Registers a processor-specific RDF parser by content-type.
        Global parsers will no longer be used by this processor.

        :param content_type: the content-type for the parser.
        :param parser(input): the parser function (takes a string as
                 a parameter and returns an RDF dataset).
        """
        self._rdf_parsers[content_type] = parser

    def unregister_rdf_parser(self, content_type):
        """
        Unregisters a process-specific RDF parser by content-type.
        If there are no remaining processor-specific parsers, then the global
        parsers will be re-enabled.

        :param content_type: the content-type for the parser.
        """
        if content_type in self._rdf_parsers:
            del self._rdf_parsers[content_type]

    @staticmethod
    def has_property(subject, property):
        """
        Returns True if the given subject has the given property.

        :param subject: the subject to check.
        :param property: the property to look for.

        :return: True if the subject has the given property, False if not.
        """
        if not _is_object(subject):
            return False
        return property in subject

    @staticmethod
    def has_value(subject, property, value):
        """
         Determines if the given value is a property of the given subject.

        :param subject: the subject to check.
        :param property: the property to check.
        :param value: the value to check.

        :return: True if the value exists, False if not.
        """
        if not _is_object(subject):
            return False
        
        property_value = subject.get(property)
        if property_value is None:
            return False
        
        # Check if value is in property value
        if _is_array(property_value):
            for v in property_value:
                if JsonLdProcessor.compare_values(v, value):
                    return True
            return False
        else:
            return JsonLdProcessor.compare_values(property_value, value)

    @staticmethod
    def add_value(subject, property, value, options=None):
        """
        Adds a value to a subject. If the value is an array, all values in the
        array will be added.

        :param subject: the subject to add the value to.
        :param property: the property that relates the value to the subject.
        :param value: the value to add.
        :param [options]: the options to use:
          [propertyIsArray] True if the property is always
            an array, False if not (default: False).
          [valueIsArray] True if the value to be added should be preserved as
            an array (lists)
            (default: False).
          [allowDuplicate] True to allow duplicates, False not to (uses
            a simple shallow comparison of subject ID or value)
            (default: True).
        """
        options = {} if options is None else options
        
        property_is_array = options.get('propertyIsArray', False)
        value_is_array = options.get('valueIsArray', False)
        allow_duplicate = options.get('allowDuplicate', True)

        # Get current property value
        current_value = subject.get(property)

        # Handle array property
        if property_is_array and not _is_array(current_value):
            current_value = [] if current_value is not None else [current_value]
        
        # Handle array value
        if value_is_array and _is_array(value):
            value_array = value
        else:
            value_array = [value]

        # Add values
        for val in value_array:
            # Check for duplicates
            if not allow_duplicate:
                if JsonLdProcessor.has_value(subject, property, val):
                    continue
            
            # Add value
            if _is_array(current_value):
                current_value.append(val)
            else:
                subject[property] = val
                return

        # Set property if not already set
        if property not in subject and current_value is not None:
            subject[property] = current_value

    @staticmethod
    def get_values(subject, property):
        """
        Gets all of the values for a subject's property as an array.

        :param subject: the subject.
        :param property: the property.

        :return: all of the values for a subject's property as an array.
        """
        if not _is_object(subject):
            return []
        
        value = subject.get(property)
        if value is None:
            return []
        
        return JsonLdProcessor.arrayify(value)

    @staticmethod
    def remove_property(subject, property):
        """
        Removes a property from a subject.

        :param subject: the subject.
        :param property: the property.
        """
        if _is_object(subject) and property in subject:
            del subject[property]

    @staticmethod
    def remove_value(subject, property, value, options=None):
        """
        Removes a value from a subject.

        :param subject: the subject.
        :param property: the property that relates the value to the subject.
        :param value: the value to remove.
        :param [options]: the options to use:
          [propertyIsArray]: True if the property is always an array,
            False if not (default: False).
        """
        options = {} if options is None else options
        property_is_array = options.get('propertyIsArray', False)

        if not _is_object(subject):
            return

        # Check if property exists
        if property not in subject:
            return

        property_value = subject[property]

        # Handle non-array property
        if not _is_array(property_value):
            if not JsonLdProcessor.compare_values(property_value, value):
                return
            JsonLdProcessor.remove_property(subject, property)
            return

        # Handle array property
        new_values = []
        for v in property_value:
            if not JsonLdProcessor.compare_values(v, value):
                new_values.append(v)

        if len(new_values) == 0:
            JsonLdProcessor.remove_property(subject, property)
        elif len(new_values) == 1 and not property_is_array:
            subject[property] = new_values[0]
        else:
            subject[property] = new_values

    @staticmethod
    def compare_values(v1, v2):
        """
        Compares two JSON-LD values for equality. Two JSON-LD values will be
        considered equal if:

        1. They are both primitives of the same type and value.
        2. They are both @values with the same @value, @type, @language,
          and @index, OR
        3. They both have @ids that are the same.

        :param v1: the first value.
        :param v2: the second value.

        :return: True if v1 and v2 are considered equal, False if not.
        """
        # Check for primitives
        if not _is_object(v1) and not _is_object(v2):
            return v1 == v2

        # Check for @value
        if _is_value(v1) and _is_value(v2):
            return (v1.get('@value') == v2.get('@value') and
                    v1.get('@type') == v2.get('@type') and
                    v1.get('@language') == v2.get('@language') and
                    v1.get('@index') == v2.get('@index'))

        # Check for @id
        if _is_object(v1) and _is_object(v2):
            return v1.get('@id') == v2.get('@id')

        return False

    @staticmethod
    def get_context_value(ctx, key, type_):
        """
        Gets the value for the given active context key and type, None if none
        is set.

        :param ctx: the active context.
        :param key: the context key.
        :param [type_]: the type of value to get (eg: '@id', '@type'), if not
          specified gets the entire entry for a key, None if not found.

        :return: mixed the value.
        """
        if not _is_object(ctx) or key not in ctx:
            return None

        entry = ctx[key]
        if type_ is None:
            return entry
        
        return entry.get(type_) if _is_object(entry) else None

    @staticmethod
    def parse_nquads(input_):
        """
        Parses RDF in the form of N-Quads.

        :param input_: the N-Quads input to parse.

        :return: an RDF dataset.
        """
        return parse_nquads(input_)

    @staticmethod
    def to_nquads(dataset):
        """
        Converts an RDF dataset to N-Quads.

        :param dataset: the RDF dataset to convert.

        :return: the N-Quads string.
        """
        return serialize_nquads(dataset)

    @staticmethod
    def to_nquad(triple, graph_name=None):
        """TODO: Implement this function"""
        return serialize_nquad(triple, graph_name)

    @staticmethod
    def arrayify(value):
        """
        If value is an array, returns value, otherwise returns an array
        containing value as the only element.

        :param value: the value.

        :return: an array.
        """
        if _is_array(value):
            return value
        return [value]

    def _compact(self, active_ctx, active_property, element, options):
        """
        Recursively compacts an element using the given active context. All
        values must be in expanded form before this method is called.

        :param active_ctx: the active context to use.
        :param active_property: the compacted property with the element to
          compact, None for none.
        :param element: the element to compact.
        :param options: the compaction options.

        :return: the compacted value.
        """
        # Handle None
        if element is None:
            return None

        # Handle arrays
        if _is_array(element):
            result = []
            for item in element:
                compacted = self._compact(active_ctx, active_property, item, options)
                if compacted is not None:
                    result.append(compacted)
            return result if result else None

        # Handle non-objects
        if not _is_object(element):
            # Expand value
            return self._expand_value(active_ctx, active_property, element, options)

        # Handle @graph
        if '@graph' in element:
            graph = element['@graph']
            if not _is_array(graph):
                graph = [graph]
            
            result = []
            for item in graph:
                compacted = self._compact(active_ctx, None, item, options)
                if compacted is not None:
                    result.append(compacted)
            
            # Check for graph option
            if options.get('graph', False):
                return {'@graph': result}
            return result if result else None

        # Handle @value
        if '@value' in element:
            return self._compact_value(active_ctx, active_property, element, options)

        # Handle @id
        if '@id' in element:
            id_value = element['@id']
            # Check if it's a blank node
            if id_value.startswith('_:'):
                return id_value
            # Compact IRI
            return self._compact_iri(active_ctx, id_value, None, vocab=True)

        # Handle regular object
        result = {}
        for key, value in element.items():
            # Skip @context
            if key == '@context':
                continue

            # Expand key
            expanded_key = self._expand_iri(active_ctx, key, vocab=True)

            # Get term definition
            term_def = active_ctx.get(key)

            # Compact key
            compacted_key = self._compact_iri(active_ctx, key, value, vocab=True)

            # Handle @nest
            if term_def and '@nest' in term_def:
                nest_property = term_def['@nest']
                if nest_property not in result:
                    result[nest_property] = []
                nest_result = self._compact(active_ctx, compacted_key, value, options)
                if _is_array(nest_result):
                    result[nest_property].extend(nest_result)
                elif nest_result is not None:
                    result[nest_property].append(nest_result)
                continue

            # Compact value
            compacted_value = self._compact(active_ctx, compacted_key, value, options)
            if compacted_value is not None:
                result[compacted_key] = compacted_value

        return result if result else None

    def _expand(self, active_ctx, active_property, element, options,
        inside_list=False, inside_index=False, type_scoped_ctx=None):
        """
        Recursively expands an element using the given context. Any context in
        the element will be removed. All context URLs must have been retrieved
        before calling this method.

        :param active_ctx: the context to use.
        :param active_property: the property for the element, None for none.
        :param element: the element to expand.
        :param options: the expansion options.
        :param inside_list: True if the property is a list, False if not.
        :param inside_index: True if the element is inside an index container,
            False if not.
        :param type_scoped_ctx: an optional type-scoped active context for
            expanding values of nodes that were expressed according to
            a type-scoped context.

        :return: the expanded value.
        """
        # Handle None
        if element is None:
            return None

        # Handle arrays
        if _is_array(element):
            result = []
            for item in element:
                expanded = self._expand(active_ctx, active_property, item, options, inside_list, inside_index, type_scoped_ctx)
                if expanded is not None:
                    if _is_array(expanded):
                        result.extend(expanded)
                    else:
                        result.append(expanded)
            return result if result else None

        # Handle non-objects
        if not _is_object(element):
            return self._expand_value(active_ctx, active_property, element, options)

        # Handle @context
        if '@context' in element:
            local_ctx = element['@context']
            active_ctx = self._process_context(active_ctx, local_ctx, options)
            element = copy.deepcopy(element)
            del element['@context']

        # Handle @graph
        if '@graph' in element:
            graph = element['@graph']
            if not _is_array(graph):
                graph = [graph]
            
            result = []
            for item in graph:
                expanded = self._expand(active_ctx, None, item, options)
                if expanded is not None:
                    if _is_array(expanded):
                        result.extend(expanded)
                    else:
                        result.append(expanded)
            
            if not result:
                return {'@graph': []}
            return {'@graph': result}

        # Handle @value
        if '@value' in element:
            return self._expand_value(active_ctx, active_property, element, options)

        # Handle @list
        if '@list' in element:
            return self._expand(active_ctx, active_property, element['@list'], options, inside_list=True, inside_index=inside_index, type_scoped_ctx=type_scoped_ctx)

        # Handle regular object
        result = {}
        for key, value in element.items():
            # Skip @context
            if key == '@context':
                continue

            # Expand key
            expanded_key = self._expand_iri(active_ctx, key, vocab=True)

            # Check for @nest
            if expanded_key == '@nest':
                # Process nested properties
                if _is_array(value):
                    for nest_item in value:
                        for nest_key, nest_value in nest_item.items():
                            expanded_nest_key = self._expand_iri(active_ctx, nest_key, vocab=True)
                            expanded_nest_value = self._expand(active_ctx, expanded_nest_key, nest_value, options, inside_list, inside_index, type_scoped_ctx)
                            if expanded_nest_value is not None:
                                if expanded_nest_key in result:
                                    result[expanded_nest_key] = JsonLdProcessor.arrayify(result[expanded_nest_key])
                                    result[expanded_nest_key].extend(JsonLdProcessor.arrayify(expanded_nest_value))
                                else:
                                    result[expanded_nest_key] = expanded_nest_value
                continue

            # Get term definition
            term_def = active_ctx.get(key)
            container = term_def.get('@container') if term_def else None

            # Handle @index
            if expanded_key == '@index' and container == '@index':
                # Index container - handled specially
                pass

            # Expand value
            expanded_value = self._expand(active_ctx, expanded_key, value, options, 
                                          inside_list=(container == '@list'),
                                          inside_index=(container == '@index'),
                                          type_scoped_ctx=type_scoped_ctx)

            if expanded_value is None:
                # Call property dropped handler
                self.on_property_dropped(key)
                continue

            # Add to result
            if expanded_key in result:
                result[expanded_key] = JsonLdProcessor.arrayify(result[expanded_key])
                result[expanded_key].extend(JsonLdProcessor.arrayify(expanded_value))
            else:
                result[expanded_key] = expanded_value

        return result if result else None

    def _expand_object(self, active_ctx, active_property,
        expanded_active_property, element, expanded_parent, options,
        inside_list=False, type_key=None, type_scoped_ctx=None):
        """
        Expand each key and value of element adding to result.

        :param active_ctx: the context to use.
        :param active_property: the property for the element, None for none.
        :param expanded_active_property: the expansion of active_property
        :param element: the element to expand.
        :param expanded_parent: the expanded result into which to add values.
        :param options: the expansion options.
        :param inside_list: True if the property is a list, False if not.

        :return: the expanded value.
        """
        # This is called during object expansion
        # The main logic is in _expand
        pass

    def _flatten(self, input):
        """
        Performs JSON-LD flattening.

        :param input_: the expanded JSON-LD to flatten.

        :return: the flattened JSON-LD output.
        """
        # Create node map
        issuer = IdentifierIssuer('_:b')
        graph_map = {'@default': {}}
        
        if _is_array(input):
            for item in input:
                self._create_node_map(item, graph_map, '@default', issuer)
        else:
            self._create_node_map(input, graph_map, '@default', issuer)

        # Merge graphs
        merged = self._merge_node_map_graphs(graph_map)

        # Convert to array
        result = []
        for subject_id, subject in merged.items():
            result.append(subject)

        return result

    def _frame(self, input_, frame, options):
        """
        Performs JSON-LD framing.

        :param input_: the expanded JSON-LD to frame.
        :param frame: the expanded JSON-LD frame to use.
        :param options: the framing options.

        :return: the framed output.
        """
        # Create node map
        issuer = IdentifierIssuer('_:b')
        graph_map = {'@default': {}}
        
        if _is_array(input_):
            for item in input_:
                self._create_node_map(item, graph_map, '@default', issuer)
        else:
            self._create_node_map(input_, graph_map, '@default', issuer)

        # Validate frame
        self._validate_frame(frame)

        # Get framing flags
        flags = {
            'embed': self._get_frame_flag(frame, options, 'embed'),
            'explicit': self._get_frame_flag(frame, options, 'explicit'),
            'requireAll': self._get_frame_flag(frame, options, 'requireAll'),
            'omitDefault': self._get_frame_flag(frame, options, 'omitDefault'),
        }

        # Create state
        state = {
            'graphMap': graph_map,
            'graph': '@default',
            'flags': flags,
            'issuer': issuer,
            'embed': {},
        }

        # Match frame
        subjects = list(graph_map['@default'].keys())
        result = []
        self._match_frame(state, subjects, frame, result, None)

        return result

    def _from_rdf(self, dataset, options):
        """
        Converts an RDF dataset to JSON-LD.

        :param dataset: the RDF dataset.
        :param options: the RDF serialization options.

        :return: the JSON-LD output.
        """
        use_rdf_type = options.get('useRdfType', False)
        use_native_types = options.get('useNativeTypes', False)
        rdf_direction = options.get('rdfDirection')

        graph_map = {}
        
        # Process default graph
        default_graph = dataset.get('@default', [])
        for triple in default_graph:
            self._rdf_to_object(triple, use_native_types, rdf_direction, graph_map, '@default', use_rdf_type)

        # Process named graphs
        for graph_name, triples in dataset.items():
            if graph_name == '@default':
                continue
            for triple in triples:
                self._rdf_to_object(triple, use_native_types, rdf_direction, graph_map, graph_name, use_rdf_type)

        # Convert to JSON-LD
        result = []
        for graph_name, subjects in graph_map.items():
            for subject_id, subject in subjects.items():
                result.append(subject)

        return result

    def _process_context(self, active_ctx, local_ctx, options,
        override_protected=False, propagate=True, validate_scoped=True,
        cycles=None):
        """
        Processes a local context and returns a new active context.

        :param active_ctx: the current active context.
        :param local_ctx: the local context to process.
        :param options: the context processing options.
        :param override_protected protected terms may be cleared
            (default: False).
        :param propagate if False, retains any previously defined term,
            which can be rolled back when the descending into
            a new node object changes
            (default: True).
        :param validate_scoped: if True, load remote contexts if not already loaded.
            if False, do not load scoped contexts.

        :return: the new active context.
        """
        if cycles is None:
            cycles = {}

        # Handle string local context (remote context)
        if _is_string(local_ctx):
            # Load remote context
            context_resolver = options.get('contextResolver')
            if context_resolver is None:
                context_resolver = ContextResolver(options)
            
            remote_ctx = context_resolver.resolve(local_ctx, options)
            return self._process_context(active_ctx, remote_ctx, options, override_protected, propagate, validate_scoped, cycles)

        # Handle array local context
        if _is_array(local_ctx):
            result_ctx = active_ctx
            for ctx in local_ctx:
                result_ctx = self._process_context(result_ctx, ctx, options, override_protected, propagate, validate_scoped, cycles)
            return result_ctx

        # Handle object local context
        if not _is_object(local_ctx):
            return active_ctx

        # Clone active context
        active_ctx = self._clone_active_context(active_ctx)

        # Process each term in local context
        defined = {}
        for term, definition in local_ctx.items():
            if term == '@context':
                continue
            
            # Skip already defined
            if term in defined:
                continue

            # Check for cycles
            if term in cycles:
                raise JsonLdError(
                    'Circular context definition',
                    'jsonld.CircularContext',
                    {'term': term},
                    code='circular context definition')

            # Mark as defining
            cycles[term] = True

            # Create term definition
            self._create_term_definition(active_ctx, local_ctx, term, defined, options, override_protected, validate_scoped)

            # Remove from cycles
            del cycles[term]
            defined[term] = True

        # Handle @base
        if '@base' in local_ctx:
            base = local_ctx['@base']
            if base is None:
                active_ctx['@base'] = None
            elif _is_absolute_iri(base):
                active_ctx['@base'] = base

        # Handle @vocab
        if '@vocab' in local_ctx:
            vocab = local_ctx['@vocab']
            if vocab is None:
                active_ctx['@vocab'] = None
            elif _is_absolute_iri(vocab):
                active_ctx['@vocab'] = vocab

        # Handle @language
        if '@language' in local_ctx:
            language = local_ctx['@language']
            active_ctx['@language'] = language

        return active_ctx

    def _revert_to_previous_context(self, active_ctx):
        """TODO: Implement this function"""
        pass

    def _processing_mode(self, active_ctx, version):
        """
        Processing Mode check.

        :param active_ctx: the current active context.
        :param version: the string or numeric version to check.

        :return: True if the check matches.
        """
        ctx_version = active_ctx.get('@version')
        if version == 'json-ld-1.1':
            return ctx_version == '1.1' or ctx_version is None
        elif version == 'json-ld-1.0':
            return ctx_version == '1.0'
        return ctx_version == version

    def _check_nest_property(self, active_ctx, nest_property):
        """
        The value of `@nest` in the term definition must either be `@nest`, or a term
        which resolves to `@nest`.

        :param active_ctx: the current active context
        :param nest_property: a term in the active context or `@nest`
        """
        if nest_property == '@nest':
            return True
        
        # Check if it resolves to @nest
        term_def = active_ctx.get(nest_property)
        if term_def and isinstance(term_def, dict):
            return term_def.get('@nest') == '@nest'
        
        return False

    def _expand_language_map(self, active_ctx, language_map, direction):
        """
        Expands a language map.

        :param active_ctx: the current active context.
        :param language_map: the language map to expand.
        :param direction the direction to apply to values.

        :return: the expanded language map.
        """
        result = {}
        for lang, value in language_map.items():
            if _is_array(value):
                for v in value:
                    obj = {'@value': v}
                    if lang != '@none':
                        obj['@language'] = lang
                    if direction:
                        obj['@direction'] = direction
                    if '@index' in value:
                        obj['@index'] = value['@index']
            else:
                obj = {'@value': value}
                if lang != '@none':
                    obj['@language'] = lang
                if direction:
                    obj['@direction'] = direction
            result[lang] = obj
        return result

    def _expand_index_map(self, active_ctx, active_property, value,
        index_key, as_graph, property_index, options):
        """
        Expands in index, id or type map.

        :param active_ctx: the current active context.
        :param active_property: the property for the element, None for none.
        :param value: the object containing indexed values
        :param index_key: the key value used to index
        :param as_graph: contents should form a named graph
        :param property_index: index is a property
        """
        result = {}
        for key, val in value.items():
            # Expand value
            expanded = self._expand(active_ctx, active_property, val, options)
            
            if as_graph:
                # Create graph wrapper
                if not _is_array(expanded):
                    expanded = [expanded]
                obj = {'@graph': expanded}
                if not property_index:
                    obj['@index'] = key
                result[key] = obj
            else:
                if property_index:
                    # Add index to each value
                    if _is_array(expanded):
                        for v in expanded:
                            v['@index'] = key
                    elif expanded:
                        expanded['@index'] = key
                result[key] = expanded
        
        return result

    def _expand_value(self, active_ctx, active_property, value, options):
        """
        Expands the given value by using the coercion and keyword rules in the
        given context.

        :param active_ctx: the active context to use.
        :param active_property: the property the value is associated with.
        :param value: the value to expand.

        :return: the expanded value.
        """
        # Get term definition
        term_def = active_ctx.get(active_property) if active_property else None
        
        # Handle string/numeric/boolean values
        if _is_string(value) or _is_integer(value) or _is_double(value) or _is_bool(value):
            # Check for type coercion
            if term_def and '@type' in term_def:
                type_ = term_def['@type']
                if type_ == XSD_STRING:
                    return {'@value': str(value), '@type': XSD_STRING}
                elif type_ == XSD_INTEGER:
                    return {'@value': int(value), '@type': XSD_INTEGER}
                elif type_ == XSD_DOUBLE:
                    return {'@value': float(value), '@type': XSD_DOUBLE}
                elif type_ == XSD_BOOLEAN:
                    return {'@value': bool(value), '@type': XSD_BOOLEAN}
                elif type_ == RDF_JSON_LITERAL:
                    return {'@value': json.loads(value) if _is_string(value) else value, '@type': RDF_JSON_LITERAL}
                else:
                    # Custom type
                    return {'@value': str(value), '@type': type_}
            
            # Check for language mapping
            if term_def and '@language' in term_def:
                return {'@value': str(value), '@language': term_def['@language']}
            
            # Default: return as string
            return {'@value': str(value)}
        
        # Handle objects with @value
        if _is_object(value) and '@value' in value:
            return value
        
        # Handle arrays
        if _is_array(value):
            result = []
            for item in value:
                expanded = self._expand_value(active_ctx, active_property, item, options)
                result.append(expanded)
            return result
        
        # Default: return as-is
        return value

    def _graph_to_rdf(self, graph, issuer, options):
        """
        Creates an array of RDF triples for the given graph.

        :param graph: the graph to create RDF triples for.
        :param issuer: the IdentifierIssuer for issuing blank node identifiers.
        :param options: the RDF serialization options.

        :return: the array of RDF triples for the given graph.
        """
        triples = []
        rdf_direction = options.get('rdfDirection')
        
        for subject_id, subject in graph.items():
            # Convert subject to RDF
            subject_node = self._object_to_rdf({'@id': subject_id}, issuer, triples, rdf_direction)
            
            for property, values in subject.items():
                if property == '@id':
                    continue
                
                # Convert property to RDF
                if property == '@type':
                    predicate = RDF_TYPE
                else:
                    predicate = property
                
                # Convert values
                for value in JsonLdProcessor.arrayify(values):
                    obj = self._object_to_rdf(value, issuer, triples, rdf_direction)
                    triples.append({
                        'subject': subject_node,
                        'predicate': predicate,
                        'object': obj
                    })
        
        return triples

    def _list_to_rdf(self, list_, issuer, triples, rdf_direction):
        """
        Converts a @list value into a linked list of blank node RDF triples
        (and RDF collection).

        :param list_: the @list value.
        :param issuer: the IdentifierIssuer for issuing blank node identifiers.
        :param triples: the array of triples to append to.
        :param rdf_direction: for creating datatyped literals.

        :return: the head of the list
        """
        first = RDF_FIRST
        rest = RDF_REST
        nil = RDF_NIL
        
        # Create list head
        head = None
        tail = None
        
        for item in list_:
            # Create blank node for this item
            blank_id = issuer.issue()
            
            # Convert item to RDF
            item_rdf = self._object_to_rdf(item, issuer, triples, rdf_direction)
            
            # Add rdf:first
            triples.append({
                'subject': {'type': 'blank node', 'value': blank_id},
                'predicate': first,
                'object': item_rdf
            })
            
            if head is None:
                head = {'type': 'blank node', 'value': blank_id}
            
            # Link to previous
            if tail is not None:
                triples.append({
                    'subject': tail,
                    'predicate': rest,
                    'object': {'type': 'blank node', 'value': blank_id}
                })
            
            tail = {'type': 'blank node', 'value': blank_id}
        
        # Add rdf:nil at end
        if tail is not None:
            triples.append({
                'subject': tail,
                'predicate': rest,
                'object': {'type': 'iri', 'value': nil}
            })
        else:
            head = {'type': 'iri', 'value': nil}
        
        return head

    def _object_to_rdf(self, item, issuer, triples, rdf_direction):
        """
        Converts a JSON-LD value object to an RDF literal or a JSON-LD string
        or node object to an RDF resource.

        :param item: the JSON-LD value or node object.
        :param issuer: the IdentifierIssuer for issuing blank node identifiers.
        :param triples: the array of triples to append list entries to.
        :param rdf_direction: for creating datatyped literals.
        :param rdf_direction: for creating datatyped literals.

        :return: the RDF literal or RDF resource.
        """
        # Handle @value
        if '@value' in item:
            value = item['@value']
            type_ = item.get('@type')
            language = item.get('@language')
            direction = item.get('@direction')
            
            # Create literal
            if type_:
                return {'type': 'literal', 'value': value, 'datatype': type_}
            elif language or direction:
                lang_tag = language if language else ''
                return {'type': 'literal', 'value': value, 'language': lang_tag}
            elif rdf_direction and direction:
                # i18n-datatype
                return {'type': 'literal', 'value': value, 'datatype': RDF_JSON_LITERAL, 'direction': direction}
            else:
                return {'type': 'literal', 'value': str(value)}
        
        # Handle @list
        if '@list' in item:
            return self._list_to_rdf(item['@list'], issuer, triples, rdf_direction)
        
        # Handle @id
        if '@id' in item:
            id_value = item['@id']
            if id_value.startswith('_:'):
                return {'type': 'blank node', 'value': id_value}
            return {'type': 'iri', 'value': id_value}
        
        # Handle string (relative IRI)
        if _is_string(item):
            return {'type': 'iri', 'value': item}
        
        # Default: create blank node
        blank_id = issuer.issue()
        return {'type': 'blank node', 'value': blank_id}

    def _rdf_to_object(self, o, use_native_types, rdf_direction, graph_map, graph_name, use_rdf_type):
        """
        Converts an RDF triple object to a JSON-LD object.

        :param o: the RDF triple object to convert.
        :param use_native_types: True to output native types, False not to.
        :param rdf_direction: Only 'i18n-datatype' is supported.
        :param graph_map: the graph map to add to.
        :param graph_name: the name of the graph.
        :param use_rdf_type: True to use rdf:type, False to use @type.

        :return: the JSON-LD object.
        """
        # Get or create subject in graph
        if graph_name not in graph_map:
            graph_map[graph_name] = {}
        
        # Handle subject
        subject = o.get('subject', {})
        subject_value = subject.get('value')
        
        if subject_value not in graph_map[graph_name]:
            graph_map[graph_name][subject_value] = {'@id': subject_value}
        
        subject_node = graph_map[graph_name][subject_value]
        
        # Handle predicate
        predicate = o.get('predicate', {})
        predicate_value = predicate.get('value')
        
        # Handle object
        obj = o.get('object', {})
        obj_type = obj.get('type')
        obj_value = obj.get('value')
        
        # Convert to JSON-LD
        if obj_type == 'literal':
            # Create value object
            value_obj = {'@value': obj_value}
            
            if obj.get('datatype'):
                datatype = obj['datatype']
                if use_native_types:
                    if datatype == XSD_STRING:
                        pass  # Keep as string
                    elif datatype == XSD_INTEGER:
                        value_obj['@value'] = int(obj_value)
                    elif datatype == XSD_DOUBLE:
                        value_obj['@value'] = float(obj_value)
                    elif datatype == XSD_BOOLEAN:
                        value_obj['@value'] = obj_value.lower() == 'true'
                    else:
                        value_obj['@type'] = datatype
                else:
                    value_obj['@type'] = datatype
            
            if obj.get('language'):
                value_obj['@language'] = obj['language']
            
            if obj.get('direction'):
                value_obj['@direction'] = obj['direction']
            
            JsonLdProcessor.add_value(subject_node, predicate_value, value_obj, propertyIsArray=True)
        else:
            # IRI or blank node
            if obj_type == 'blank node':
                obj_id = '_:' + obj_value
            else:
                obj_id = obj_value
            
            JsonLdProcessor.add_value(subject_node, predicate_value, {'@id': obj_id}, propertyIsArray=True)

    def _create_node_map(self, input_, graph_map, active_graph, issuer,
        active_subject=None, active_property=None, list_=None):
        """
        Recursively flattens the subjects in the given JSON-LD expanded
        input into a node map.

        :param input_: the JSON-LD expanded input.
        :param graph_map: a map of graph name to subject map.
        :param active_graph: the name of the current graph.
        :param issuer: the IdentifierIssuer for issuing blank node identifiers.
        :param active_subject: the name assigned to the current input if it is a bnode.
        :param active_property: property within current node.
        :param list_: the list to append to, None for none.
        """
        # Handle arrays
        if _is_array(input_):
            for item in input_:
                self._create_node_map(item, graph_map, active_graph, issuer, active_subject, active_property, list_)
            return

        # Handle None
        if input_ is None:
            return

        # Handle non-objects
        if not _is_object(input_):
            if list_ is not None:
                JsonLdProcessor.add_value(list_, '@list', input_, propertyIsArray=True)
            return

        # Create graph if needed
        if active_graph not in graph_map:
            graph_map[active_graph] = {}

        # Get @id or create blank node
        if '@id' in input_:
            subject_id = input_['@id']
        else:
            subject_id = issuer.issue()

        # Create subject if needed
        if subject_id not in graph_map[active_graph]:
            graph_map[active_graph][subject_id] = {'@id': subject_id}

        subject = graph_map[active_graph][subject_id]

        # Handle @graph
        if '@graph' in input_:
            graph = input_['@graph']
            graph_id = input_.get('@id', '@default')
            
            # Recurse into graph
            if _is_array(graph):
                for item in graph:
                    self._create_node_map(item, graph_map, graph_id, issuer)
            else:
                self._create_node_map(graph, graph_map, graph_id, issuer)
            return

        # Handle @list
        if '@list' in input_:
            list_obj = {'@list': []}
            self._create_node_map(input_['@list'], graph_map, active_graph, issuer, subject_id, active_property, list_obj)
            JsonLdProcessor.add_value(subject, active_property, list_obj, propertyIsArray=True)
            return

        # Handle properties
        for property, value in input_.items():
            if property == '@id' or property == '@graph':
                continue

            # Handle @reverse
            if property == '@reverse':
                for reverse_prop, reverse_values in value.items():
                    for reverse_value in JsonLdProcessor.arrayify(reverse_values):
                        if '@id' in reverse_value:
                            reverse_id = reverse_value['@id']
                        else:
                            reverse_id = issuer.issue()
                        
                        if reverse_id not in graph_map[active_graph]:
                            graph_map[active_graph][reverse_id] = {'@id': reverse_id}
                        
                        JsonLdProcessor.add_value(
                            graph_map[active_graph][reverse_id],
                            reverse_prop,
                            {'@id': subject_id},
                            propertyIsArray=True
                        )
                continue

            # Handle @index
            if property == '@index':
                continue

            # Recurse into value
            if _is_array(value):
                for item in value:
                    self._create_node_map(item, graph_map, active_graph, issuer, subject_id, property)
            else:
                self._create_node_map(value, graph_map, active_graph, issuer, subject_id, property)

    def _merge_node_map_graphs(self, graph_map):
        """
        Merge separate named graphs into a single merged graph including
        all nodes from the default graph and named graphs.

        :param graph_map: a map of graph name to subject map.

        :return: merged graph map.
        """
        merged = {}
        
        # Merge default graph
        if '@default' in graph_map:
            for subject_id, subject in graph_map['@default'].items():
                merged[subject_id] = subject
        
        # Merge named graphs
        for graph_name, graph in graph_map.items():
            if graph_name == '@default':
                continue
            
            for subject_id, subject in graph.items():
                if subject_id not in merged:
                    merged[subject_id] = subject
                else:
                    # Merge subjects
                    for prop, value in subject.items():
                        if prop not in merged[subject_id]:
                            merged[subject_id][prop] = value
                        else:
                            existing = merged[subject_id][prop]
                            if not _is_array(existing):
                                existing = [existing]
                            existing.extend(JsonLdProcessor.arrayify(value))
                            merged[subject_id][prop] = existing
        
        return merged

    def _match_frame(self, state, subjects, frame, parent, property):
        """
        Frames subjects according to the given frame.

        :param state: the current framing state.
        :param subjects: the subjects to filter.
        :param frame: the frame.
        :param parent: the parent subject or top-level array.
        :param property: the parent property, initialized to None.
        """
        # Filter subjects
        matches = self._filter_subjects(state, subjects, frame, state['flags'])

        # Process matches
        for subject_id in matches:
            subject = state['graphMap'][state['graph']].get(subject_id, {})
            
            # Check for circular reference
            if self._creates_circular_reference(subject_id, state['graph'], state.get('stack', [])):
                continue
            
            # Create output
            output = {'@id': subject_id}
            
            # Add properties
            for prop, value in subject.items():
                if prop == '@id':
                    continue
                
                # Get frame for property
                prop_frame = frame.get(prop, {})
                if not prop_frame:
                    prop_frame = self._create_implicit_frame(state['flags'])
                
                # Recurse
                self._match_frame(state, JsonLdProcessor.arrayify(value), prop_frame, output, prop)
            
            # Add to parent
            self._add_frame_output(parent, property, output)

    def _create_implicit_frame(self, flags):
        """
        Creates an implicit frame when recursing through subject matches. If
        a frame doesn't have an explicit frame for a particular property, then
        a wildcard child frame will be created that uses the same flags that
        the parent frame used.

        :param flags: the current framing flags.

        :return: the implicit frame.
        """
        return {
            '@embed': flags.get('embed', '@last'),
            '@explicit': flags.get('explicit', False),
            '@requireAll': flags.get('requireAll', False),
            '@omitDefault': flags.get('omitDefault', False),
        }

    def _creates_circular_reference(self, subject_to_embed, graph,
        subject_stack):
        """
        Checks the current subject stack to see if embedding the given subject
        would cause a circular reference.

        :param subject_to_embed: the subject to embed.
        :param graph: the graph the subject to embed is in.
        :param subject_stack: the current stack of subjects.

        :return: true if a circular reference would be created, false if not.
        """
        return subject_to_embed in subject_stack

    def _get_frame_flag(self, frame, options, name):
        """
        Gets the frame flag value for the given flag name.

        :param frame: the frame.
        :param options: the framing options.
        :param name: the flag name.

        :return: the flag value.
        """
        # Check frame first
        if name in frame:
            return frame[name]
        
        # Check options
        if name in options:
            return options[name]
        
        # Default values
        defaults = {
            'embed': '@last',
            'explicit': False,
            'requireAll': False,
            'omitDefault': False,
        }
        
        return defaults.get(name)

    def _validate_frame(self, frame):
        """
        Validates a JSON-LD frame, throwing an exception if the frame is
        invalid.

        :param frame: the frame to validate.
        """
        if not _is_object(frame):
            raise JsonLdError(
                'Invalid JSON-LD frame',
                'jsonld.InvalidFrame',
                {'frame': frame},
                code='invalid frame')

    def _filter_subjects(self, state, subjects, frame, flags):
        """
        Returns a map of all of the subjects that match a parsed frame.

        :param state: the current framing state.
        :param subjects: the set of subjects to filter.
        :param frame: the parsed frame.
        :param flags: the frame flags.

        :return: all of the matched subjects.
        """
        matches = []
        
        for subject_id in subjects:
            subject = state['graphMap'][state['graph']].get(subject_id)
            if subject and self._filter_subject(state, subject, frame, flags):
                matches.append(subject_id)
        
        return matches

    def _filter_subject(self, state, subject, frame, flags):
        """
        Returns True if the given subject matches the given frame.

        Matches either based on explicit type inclusion where the node has any
        type listed in the frame. If the frame has empty types defined matches
        nodes not having a @type. If the frame has a type of {} defined matches
        nodes having any type defined.

        Otherwise, does duck typing, where the node must have all of the
        properties defined in the frame.

        :param state: the current framing state.
        :param subject: the subject to check.
        :param frame: the frame to check.
        :param flags: the frame flags.

        :return: True if the subject matches, False if not.
        """
        # Check @id
        if '@id' in frame:
            if subject.get('@id') != frame['@id']:
                return False
        
        # Check @type
        if '@type' in frame:
            frame_types = frame['@type']
            subject_types = subject.get('@type', [])
            
            if _is_array(subject_types):
                subject_types = subject_types
            else:
                subject_types = [subject_types] if subject_types else []
            
            if _is_array(frame_types):
                if not frame_types:
                    # Frame has empty types - match nodes without @type
                    if subject_types:
                        return False
                else:
                    # Frame has types - check for intersection
                    if not any(t in frame_types for t in subject_types):
                        return False
            elif _is_object(frame_types):
                if not frame_types:
                    # Frame has {} - match nodes with any type
                    if not subject_types:
                        return False
                else:
                    # Frame has type object
                    pass
            else:
                # Single type
                if frame_types not in subject_types:
                    return False
        
        # Check other properties
        require_all = flags.get('requireAll', False)
        
        for prop, frame_value in frame.items():
            if prop in ('@id', '@type', '@graph', '@embed', '@explicit', '@omitDefault', '@requireAll'):
                continue
            
            # Check if subject has property
            if prop not in subject:
                if require_all:
                    return False
                continue
            
            # Check value
            subject_values = JsonLdProcessor.arrayify(subject[prop])
            frame_values = JsonLdProcessor.arrayify(frame_value)
            
            # For each frame value, check if there's a matching subject value
            match_found = False
            for fv in frame_values:
                for sv in subject_values:
                    if self._node_match(state, fv, sv, flags):
                        match_found = True
                        break
                if match_found:
                    break
            
            if not match_found and require_all:
                return False
        
        return True

    def _remove_embed(self, state, id_):
        """
        Removes an existing embed.

        :param state: the current framing state.
        :param id_: the @id of the embed to remove.
        """
        if id_ in state['embed']:
            del state['embed'][id_]

    def _add_frame_output(self, parent, property, output):
        """
        Adds framing output to the given parent.

        :param parent: the parent to add to.
        :param property: the parent property.
        :param output: the output to add.
        """
        if parent is None:
            return
        
        if property is None:
            # Top-level
            if _is_array(parent):
                parent.append(output)
        else:
            # Nested
            if property not in parent:
                parent[property] = output
            else:
                existing = parent[property]
                if not _is_array(existing):
                    existing = [existing]
                    parent[property] = existing
                existing.append(output)

    def _node_match(self, state, pattern, value, flags):
        """
        Node matches if it is a node, and matches the pattern as a frame.

        :param state: the current framing state.
        :param pattern: used to match value.
        :param value: to check.
        :param flags: the frame flags.
        """
        # Check if value is a node
        if not _is_object(value):
            return False
        
        # Check if pattern is empty
        if not pattern:
            return True
        
        # Check @value
        if '@value' in value:
            return self._value_match(pattern, value)
        
        # Check @id
        if '@id' in value:
            if '@id' in pattern:
                return value['@id'] == pattern['@id']
            return True
        
        return False

    def _value_match(self, pattern, value):
        """
        Value matches if it is a value and matches the value pattern

        - `pattern` is empty
        - @values are the same, or `pattern[@value]` is a wildcard,
        - @types are the same or `value[@type]` is not None
          and `pattern[@type]` is `{}` or `value[@type]` is None
          and `pattern[@type]` is None or `[]`, and
        - @languages are the same or `value[@language]` is not None
          and `pattern[@language]` is `{}`, or `value[@language]` is None
          and `pattern[@language]` is None or `[]`

        :param pattern: used to match value.
        :param value: to check.
        """
        # Check if pattern is empty
        if not pattern:
            return True
        
        # Check @value
        if '@value' in pattern:
            if '@value' not in value:
                return False
            if pattern['@value'] != value['@value']:
                return False
        
        # Check @type
        if '@type' in pattern:
            if '@type' not in value:
                if pattern['@type'] is None or pattern['@type'] == []:
                    return True
                return False
            if pattern['@type'] != value['@type']:
                if _is_object(pattern['@type']) and not pattern['@type']:
                    return True
                return False
        
        # Check @language
        if '@language' in pattern:
            if '@language' not in value:
                if pattern['@language'] is None or pattern['@language'] == []:
                    return True
                return False
            if pattern['@language'] != value['@language']:
                if _is_object(pattern['@language']) and not pattern['@language']:
                    return True
                return False
        
        return True

    def _cleanup_preserve(self, input_, options):
        """
        Removes the @preserve keywords as the last step of the framing
        algorithm.

        :param input_: the framed, compacted output.
        :param options: the compaction options used.

        :return: the resulting output.
        """
        if _is_array(input_):
            result = []
            for item in input_:
                cleaned = self._cleanup_preserve(item, options)
                if cleaned is not None:
                    result.append(cleaned)
            return result if result else None
        
        if not _is_object(input_):
            return input_
        
        # Handle @preserve
        if '@preserve' in input_:
            return input_['@preserve']
        
        # Process object
        result = {}
        for key, value in input_.items():
            cleaned = self._cleanup_preserve(value, options)
            if cleaned is not None:
                result[key] = cleaned
        
        return result if result else None

    def _cleanup_null(self, input_, options):
        """
        Replace '@null' with None, removing it from arrays.

        :param input_: the framed, compacted output.
        :param options: the compaction options used.

        :return: the resulting output.
        """
        if _is_array(input_):
            result = []
            for item in input_:
                cleaned = self._cleanup_null(item, options)
                if cleaned is not None:
                    result.append(cleaned)
            return result if result else None
        
        if not _is_object(input_):
            return input_
        
        # Handle @null
        if input_ == {'@null': True}:
            return None
        
        # Process object
        result = {}
        for key, value in input_.items():
            if key == '@null':
                continue
            cleaned = self._cleanup_null(value, options)
            if cleaned is not None:
                result[key] = cleaned
        
        return result if result else None

    def _select_term(self, active_ctx, iri, value, containers,
        type_or_language, type_or_language_value):
        """
        Picks the preferred compaction term from the inverse context entry.

        :param active_ctx: the active context.
        :param iri: the IRI to pick the term for.
        :param value: the value to pick the term for.
        :param containers: the preferred containers.
        :param type_or_language: either '@type' or '@language'.
        :param type_or_language_value: the preferred value for '@type' or
          '@language'

        :return: the preferred term.
        """
        # Get inverse context
        inverse_ctx = self._get_inverse_context(active_ctx)
        
        if iri not in inverse_ctx:
            return None
        
        iri_entry = inverse_ctx[iri]
        
        # Find best match
        for container in containers:
            if container not in iri_entry:
                continue
            
            container_entry = iri_entry[container]
            
            if type_or_language not in container_entry:
                continue
            
            type_or_language_entry = container_entry[type_or_language]
            
            if type_or_language_value in type_or_language_entry:
                return type_or_language_entry[type_or_language_value]
        
        return None

    def _compact_iri(self, active_ctx, iri, value=None, vocab=False, base=
        None, reverse=False):
        """
        Compacts an IRI or keyword into a term or CURIE if it can be. If the
        IRI has an associated value it may be passed.

        :param active_ctx: the active context to use.
        :param iri: the IRI to compact.
        :param value: the value to check or None.
        :param vocab: True to compact using @vocab if available, False not to.
        :param base: the absolute URL to use for compacting document-relative IRIs.
        :param reverse: True if a reverse property is being compacted, False if
          not.

        :return: the compacted term, prefix, keyword alias, or original IRI.
        """
        # Check for keyword
        if iri in KEYWORDS:
            return iri
        
        # Check for @vocab
        if vocab and '@vocab' in active_ctx:
            vocab = active_ctx['@vocab']
            if iri.startswith(vocab):
                suffix = iri[len(vocab):]
                # Check if suffix is a term
                if suffix in active_ctx:
                    return suffix
                return iri
        
        # Check for term definitions
        for term, term_def in active_ctx.items():
            if not _is_object(term_def):
                continue
            
            if term_def.get('@id') == iri:
                return term
            
            # Check for prefix
            if '@prefix' in term_def and iri.startswith(term + ':'):
                prefix = term
                suffix = iri[len(prefix) + 1:]
                return prefix + ':' + suffix
        
        # Return original IRI
        return iri

    def _compact_value(self, active_ctx, active_property, value, options):
        """
        Performs value compaction on an object with @value or @id as the only
        property.

        :param active_ctx: the active context.
        :param active_property: the active property that points to the value.
        :param value: the value to compact.
        """
        # Get term definition
        term_def = active_ctx.get(active_property)
        
        # Check for type coercion
        if term_def and '@type' in term_def:
            type_ = term_def['@type']
            if type_ == value.get('@type'):
                # Return just the value
                return value.get('@value')
        
        # Check for language mapping
        if term_def and '@language' in term_def:
            if term_def['@language'] == value.get('@language'):
                return value.get('@value')
        
        # Return full value object
        return value

    def _create_term_definition(self, active_ctx, local_ctx, term, defined,
        options, override_protected=False, validate_scoped=True):
        """
        Creates a term definition during context processing.

        :param active_ctx: the current active context.
        :param local_ctx: the local context being processed.
        :param term: the key in the local context to define the mapping for.
        :param defined: a map of defining/defined keys to detect cycles
          and prevent double definitions.
        :param options: the context processing options.
        :param override_protected protected terms may be cleared
            (default: False).
        :param validate_scoped: if True, load remote contexts if not already loaded.
            if False, do not load scoped contexts.
        """
        # Get value from local context
        value = local_ctx.get(term)
        
        # Handle None value (disable term)
        if value is None:
            active_ctx[term] = None
            defined[term] = True
            return
        
        # Handle string value (simple IRI mapping)
        if _is_string(value):
            if _is_absolute_iri(value):
                active_ctx[term] = {'@id': value}
            else:
                # Relative IRI - expand first
                expanded = self._expand_iri(active_ctx, value, vocab=True)
                active_ctx[term] = {'@id': expanded}
            defined[term] = True
            return
        
        # Handle object value
        if not _is_object(value):
            raise JsonLdError(
                'Invalid term definition',
                'jsonld.InvalidTermDefinition',
                {'term': term, 'value': value},
                code='invalid term definition')
        
        # Check for protected
        if not override_protected and term in active_ctx:
            existing = active_ctx[term]
            if existing and existing.get('@protected'):
                raise JsonLdError(
                    'Cannot override protected term',
                    'jsonld.ProtectedTerm',
                    {'term': term},
                    code='protected term')
        
        # Create definition
        definition = {}
        
        # Handle @id
        if '@id' in value:
            id_value = value['@id']
            if id_value != term:
                definition['@id'] = id_value
        elif _is_absolute_iri(term):
            definition['@id'] = term
        else:
            # Use term as @id
            definition['@id'] = term
        
        # Handle @type
        if '@type' in value:
            type_value = value['@type']
            if _is_absolute_iri(type_value):
                definition['@type'] = type_value
            elif type_value == '@json' or type_value == '@none':
                definition['@type'] = type_value
            else:
                raise JsonLdError(
                    'Invalid @type value',
                    'jsonld.InvalidTypeMapping',
                    {'type': type_value},
                    code='invalid type mapping')
        
        # Handle @container
        if '@container' in value:
            container = value['@container']
            if container in ['@list', '@set', '@index', '@type']:
                definition['@container'] = container
            elif _is_array(container):
                # Handle container arrays
                definition['@container'] = container
            else:
                definition['@container'] = container
        
        # Handle @context
        if '@context' in value:
            context = value['@context']
            # Process scoped context
            if validate_scoped:
                definition['@context'] = context
        
        # Handle @language
        if '@language' in value:
            definition['@language'] = value['@language']
        
        # Handle @direction
        if '@direction' in value:
            definition['@direction'] = value['@direction']
        
        # Handle @nest
        if '@nest' in value:
            nest_value = value['@nest']
            if nest_value == '@nest' or self._check_nest_property(active_ctx, nest_value):
                definition['@nest'] = nest_value
            else:
                raise JsonLdError(
                    'Invalid @nest value',
                    'jsonld.InvalidNestValue',
                    {'nest': nest_value},
                    code='invalid nest value')
        
        # Handle @prefix
        if '@prefix' in value:
            definition['@prefix'] = value['@prefix']
        
        # Handle @protected
        if '@protected' in value:
            definition['@protected'] = value['@protected']
        
        # Handle @reverse
        if '@reverse' in value:
            definition['@reverse'] = value['@reverse']
        
        # Set definition
        active_ctx[term] = definition
        defined[term] = True

    def _expand_iri(self, active_ctx, value, base=None, vocab=False,
        local_ctx=None, defined=None):
        """
        Expands a string value to a full IRI. The string may be a term, a
        prefix, a relative IRI, or an absolute IRI. The associated absolute
        IRI will be returned.

        :param active_ctx: the current active context.
        :param value: the string value to expand.
        :param base: str to expand relative to the active context @base or this value,
            None to not perform document-relative expansion.
        :param vocab: True to concatenate after @vocab, False not to.
        :param local_ctx: the local context being processed (only given if
          called during context processing).
        :param defined: a map for tracking cycles in context definitions (only
          given if called during context processing).

        :return: the expanded value.
        """
        # Check for keyword
        if value.startswith('@'):
            return value
        
        # Check for absolute IRI
        if _is_absolute_iri(value):
            return value
        
        # Check for blank node
        if value.startswith('_:'):
            return value
        
        # Check for prefix:suffix
        if ':' in value:
            prefix, suffix = value.split(':', 1)
            if prefix in active_ctx:
                term_def = active_ctx[prefix]
                if term_def and '@id' in term_def:
                    return term_def['@id'] + suffix
            return value
        
        # Check for @vocab
        if vocab and '@vocab' in active_ctx:
            vocab = active_ctx['@vocab']
            if vocab:
                return vocab + value
        
        # Check for @base
        if base and not vocab:
            return resolve(value, base)
        
        # Return as-is
        return value

    def _get_initial_context(self, options):
        """
        Gets the initial context.

        :param options: the options to use.
          [base] the document base IRI.

        :return: the initial context.
        """
        # Create initial context
        ctx = {
            '@base': options.get('base', DEFAULT_BASE_IRI) if options else DEFAULT_BASE_IRI,
            '@vocab': None,
            '@language': None,
            '@version': '1.1' if options and options.get('processingMode') != 'json-ld-1.0' else '1.0',
        }
        
        # Add initial contexts
        for key, value in INITIAL_CONTEXTS.items():
            ctx[key] = value
        
        return ctx

    def _get_inverse_context(self, active_ctx):
        """
        Generates an inverse context for use in the compaction algorithm, if
        not already generated for the given active context.

        :param active_ctx: the active context to use.

        :return: the inverse context.
        """
        # Check cache
        ctx_id = id(active_ctx)
        if ctx_id in _inverse_context_cache:
            return _inverse_context_cache[ctx_id]
        
        # Create inverse context
        inverse = {}
        
        # Process each term
        for term, term_def in active_ctx.items():
            if not _is_object(term_def):
                continue
            
            iri = term_def.get('@id', term)
            container = term_def.get('@container', '@none')
            
            # Create entry
            if iri not in inverse:
                inverse[iri] = {}
            
            if container not in inverse[iri]:
                inverse[iri][container] = {}
            
            # Add type/language mappings
            if '@type' in term_def:
                type_ = term_def['@type']
                if container not in inverse[iri]:
                    inverse[iri][container] = {}
                inverse[iri][container]['@type'] = {type_: term}
            elif '@language' in term_def:
                language = term_def['@language']
                if container not in inverse[iri]:
                    inverse[iri][container] = {}
                inverse[iri][container]['@language'] = {language: term}
            else:
                # Default
                if container not in inverse[iri]:
                    inverse[iri][container] = {}
                inverse[iri][container]['@language'] = {'@none': term}
        
        # Cache
        _inverse_context_cache[ctx_id] = inverse
        
        return inverse

    def _clone_active_context(self, active_ctx):
        """
        Clones an active context, creating a child active context.

        :param active_ctx: the active context to clone.

        :return: a clone (child) of the active context.
        """
        return copy.deepcopy(active_ctx)

class JsonLdError(Exception):
    """
    Base class for JSON-LD errors.
    """

    def __init__(self, message, type_, details=None, code=None):
        Exception.__init__(self, message)
        self.type = type_
        self.details = details
        self.code = code

    def __str__(self):
        rval = str(self.args)
        rval += '\nType: ' + self.type
        if self.code:
            rval += '\nCode: ' + self.code
        if self.details:
            rval += '\nDetails: ' + repr(self.details)
        return rval

def _is_keyword(v):
    """
    Returns whether or not the given value is a keyword.

    :param v: the value to check.

    :return: True if the value is a keyword, False if not.
    """
    if not _is_string(v):
        return False
    return v in KEYWORDS


def _is_object(v):
    """
    Returns True if the given value is an Object.

    :param v: the value to check.

    :return: True if the value is an Object, False if not.
    """
    return isinstance(v, (dict, frozendict))


def _is_empty_object(v):
    """
    Returns True if the given value is an empty Object.

    :param v: the value to check.

    :return: True if the value is an empty Object, False if not.
    """
    return _is_object(v) and len(v) == 0


def _is_array(v):
    """
    Returns True if the given value is an Array.

    :param v: the value to check.

    :return: True if the value is an Array, False if not.
    """
    return isinstance(v, list)


def _is_string(v):
    """
    Returns True if the given value is a String.

    :param v: the value to check.

    :return: True if the value is a String, False if not.
    """
    return isinstance(v, str)


def _validate_type_value(v, is_frame):
    """
    Raises an exception if the given value is not a valid @type value.

    :param v: the value to check.
    """
    if _is_string(v):
        return

    if _is_array(v) and all(_is_string(vv) for vv in v):
        return

    if is_frame and _is_object(v):
        if len(v) == 0:
            return
        if (len(v) == 1 and
                '@default' in v and
                all(_is_string(vv) for vv in v['@default'])):
            return

    raise JsonLdError(
        'Invalid JSON-LD syntax; "@type" value must be a string, an array '
        'of strings, or an empty object.',
        'jsonld.SyntaxError', {'value': v}, code='invalid type value')


def _is_bool(v):
    """
    Returns True if the given value is a Boolean.

    :param v: the value to check.

    :return: True if the value is a Boolean, False if not.
    """
    return isinstance(v, bool)


def _is_integer(v):
    """
    Returns True if the given value is an Integer.

    :param v: the value to check.

    :return: True if the value is an Integer, False if not.
    """
    return isinstance(v, Integral)


def _is_double(v):
    """
    Returns True if the given value is a Double.

    :param v: the value to check.

    :return: True if the value is a Double, False if not.
    """
    return not isinstance(v, Integral) and isinstance(v, Real)


def _canonicalize_double(value: float) -> str:
    """Convert a float value to canonical lexical form of `xsd:double`."""
    return re.sub(
        r'(\d)0*E\+?0*(\d)', r'\1E\2',
        (f'{value:1.15E}'))


def _is_numeric(v):
    """
    Returns True if the given value is numeric.

    :param v: the value to check.

    :return: True if the value is numeric, False if not.
    """
    try:
        float(v)
        return True
    except ValueError:
        return False


def _is_subject(v):
    """
    Returns True if the given value is a subject with properties.

    :param v: the value to check.

    :return: True if the value is a subject with properties, False if not.
    """
    # Note: A value is a subject if all of these hold True:
    # 1. It is an Object.
    # 2. It is not a @value, @set, or @list.
    # 3. It has more than 1 key OR any existing key is not @id.
    rval = False
    if (_is_object(v) and
            '@value' not in v and '@set' not in v and '@list' not in v):
        rval = len(v) > 1 or '@id' not in v
    return rval


def _is_subject_reference(v):
    """
    Returns True if the given value is a subject reference.

    :param v: the value to check.

    :return: True if the value is a subject reference, False if not.
    """
    # Note: A value is a subject reference if all of these hold True:
    # 1. It is an Object.
    # 2. It has a single key: @id.
    return (_is_object(v) and len(v) == 1 and '@id' in v)


def _is_value(v):
    """
    Returns True if the given value is a @value.

    :param v: the value to check.

    :return: True if the value is a @value, False if not.
    """
    # Note: A value is a @value if all of these hold True:
    # 1. It is an Object.
    # 2. It has the @value property.
    return _is_object(v) and '@value' in v


def _is_list(v):
    """
    Returns True if the given value is a @list.

    :param v: the value to check.

    :return: True if the value is a @list, False if not.
    """
    # Note: A value is a @list if all of these hold True:
    # 1. It is an Object.
    # 2. It has the @list property.
    return _is_object(v) and '@list' in v


def _is_graph(v):
    """
    Note: A value is a graph if all of these hold true:
    1. It is an object.
    2. It has an `@graph` key.
    3. It may have '@id' or '@index'

    :param v: the value to check.

    :return: True if the value is a graph object
    """
    return (_is_object(v) and '@graph' in v and
        len([k for k, vv in v.items() if (k != '@id' and k != '@index')]) == 1)


def _is_simple_graph(v):
    """
    Returns true if the given value is a simple @graph

    :param v: the value to check.

    :return: True if the value is a simple graph object
    """
    return _is_graph(v) and '@id' not in v


def _is_bnode(v):
    """
    Returns True if the given value is a blank node.

    :param v: the value to check.

    :return: True if the value is a blank node, False if not.
    """
    # Note: A value is a blank node if all of these hold True:
    # 1. It is an Object.
    # 2. If it has an @id key its value begins with '_:'.
    # 3. It has no keys OR is not a @value, @set, or @list.
    rval = False
    if _is_object(v):
        if '@id' in v:
            rval = str(v['@id']).startswith('_:')
        else:
            rval = (
                len(v) == 0 or
                not ('@value' in v or '@set' in v or '@list' in v))
    return rval


def _is_absolute_iri(v):
    """
    Returns True if the given value is an absolute IRI, False if not.

    :param v: the value to check.

    :return: True if the value is an absolute IRI, False if not.
    """
    return _is_string(v) and re.match(r'^([A-Za-z][A-Za-z0-9+-.]*|_):[^\s]*$', v)


def _is_relative_iri(v):
    """
    Returns true if the given value is a relative IRI, false if not.
    Note: this is a weak check.

    :param v: the value to check.

    :return: True if the value is an absolute IRI, False if not.
    """
    return _is_string(v)

def freeze(value):
    if isinstance(value, dict):
        return frozendict(value)
    return value

# The default JSON-LD document loader.
try:
    _default_document_loader = requests_document_loader()
except ImportError:
    try:
        _default_document_loader = aiohttp_document_loader()
    except (ImportError, SyntaxError):
        _default_document_loader = dummy_document_loader()

def load_document(url,
    options,
    base=None,
    profile=None,
    request_profile=None):
    """
    Uses built-in or provided documentLoader to retrieve a parsed document.

    :param url: the URL (relative or absolute) of the remote document.
    :param base: the absolute URL to use for making url absolute.
    :param profile: When the resulting `contentType` is `text/html` or `application/xhtml+xml`,
        this option determines the profile to use for selecting a JSON-LD script elements.
    :param requestProfile: One or more IRIs to use in the request as a profile parameter.

    :return: True if the value is an absolute IRI, False if not.
    """
    # Prefer JSON-LD and JSON (q=0.8) over HTML (q=0.5) to ensure proper
    # content negotiation with servers that serve both formats at the same URL,
    # such as https://www.w3.org/ns/activitystreams
    # See: https://github.com/digitalbazaar/pyld/pull/170
    headers = {
        'Accept': (
            'application/ld+json, '
            'application/json;q=0.8, '
            'text/html;q=0.5, '
            'application/xhtml+xml;q=0.5'
        )
    }

    if request_profile:
        headers['Accept'] = (f'application/ld+json;profile={request_profile}, ') + headers['Accept']

    # FIXME: add text/html and application/xhtml+xml, if appropriate

    if 'headers' not in options:
        options['headers'] = headers
    remote_doc = options['documentLoader'](url, options)
    if base:
        remote_doc['documentUrl'] = base

    if remote_doc['document'] is None:
        raise JsonLdError(
            'No remote document found at the given URL.',
            'jsonld.NullRemoteDocument',
            code='loading document failed')
    elif _is_string(remote_doc['document']):
        try:
            if (remote_doc['contentType'] == 'text/html' or
                remote_doc['contentType'] == 'application/xhtml+xml'):
                # extract JSON from HTML
                html_options = options.copy()
                remote_doc['document'] = load_html(remote_doc['document'],
                    remote_doc['documentUrl'],
                    profile,
                    html_options)
                if 'base' in html_options:
                    remote_doc['documentUrl'] = html_options['base']
                    # also overrides any API base
                    options['base'] = html_options['base']
            else:
                # parse JSON
                remote_doc['document'] = json.loads(remote_doc['document'])
        except JsonLdError as cause:
            raise cause
        except Exception as cause:
            raise JsonLdError(
                'Could not retrieve a JSON-LD document from the URL.',
                'jsonld.LoadDocumentError',
                {'remoteDoc': remote_doc},
                code='loading document failed') from cause

    return remote_doc

def load_html(input, url, profile, options):
    """
    Load one or more script tags from an HTML source.
    Unescapes and uncomments input, returns the internal representation.
    Returns base through options

    :param input: the document to parse.
    :param url: the original URL of the document.
    :param profile: When the resulting `contentType` is `text/html` or `application/xhtml+xml`,
        this option determines the profile to use for selecting a JSON-LD script elements.
    :param requestProfile: One or more IRIs to use in the request as a profile parameter.
    :param options: the options to use.
        [base] used for setting returning the base determined by the document.
        [extractAllScripts] True to extract all JSON-LD script elements
        from HTML, False to extract just the first.

    :return: the extracted JSON.
    """
    document = lxml.html.fromstring(input)
    # potentially update options[:base]
    html_base = document.xpath('/html/head/base/@href')
    if html_base:
        # use either specified base, or document location
        effective_base = options.get('base', url)
        if effective_base:
            html_base = resolve(html_base[0], effective_base)
        options['base'] = html_base

    url_elements = urlparse(url)
    if url_elements.fragment:
        # FIXME: CGI decode
        id = url_elements.fragment
        element = document.xpath(f'//script[@id="{id}"]')
        if not element:
            raise JsonLdError(
                'No script tag found for id.',
                'jsonld.LoadDocumentError',
                {'id': id}, code='loading document failed')
        types = element[0].xpath('@type')
        if not types or not types[0].startswith('application/ld+json'):
            raise JsonLdError(
                'Wrong type for script tag.',
                'jsonld.LoadDocumentError',
                {'type': types}, code='loading document failed')
        content = element[0].text
        try:
            return json.loads(content)
        except Exception as cause:
            raise JsonLdError(
                'Invalid JSON syntax.',
                'jsonld.SyntaxError',
                {'content': content},
                code='invalid script element') from cause

    elements = []
    if profile:
        elements = document.xpath(f'//script[starts-with(@type, "application/ld+json;profile={profile}")]')
    if not elements:
        elements = document.xpath('//script[starts-with(@type, "application/ld+json")]')
    if options.get('extractAllScripts'):
        result = []
        for element in elements:
            try:
                js = json.loads(element.text)
                if _is_array(js):
                    result.extend(js)
                else:
                    result.append(js)
            except Exception as cause:
                raise JsonLdError(
                    'Invalid JSON syntax.',
                    'jsonld.SyntaxError',
                    {'content': element.text},
                    code='invalid script element') from cause
        return result
    elif elements:
        try:
            return json.loads(elements[0].text)
        except Exception as cause:
            raise JsonLdError(
                'Invalid JSON syntax.',
                'jsonld.SyntaxError',
                {'content': elements[0].text},
                code='invalid script element') from cause
    else:
        raise JsonLdError(
            'No script tag found.',
            'jsonld.LoadDocumentError',
            {'type': type}, code='loading document failed')

# Registered global RDF parsers hashed by content-type.
_rdf_parsers = {}

# register the N-Quads RDF parser
register_rdf_parser('application/n-quads', JsonLdProcessor.parse_nquads)
register_rdf_parser('application/nquads', JsonLdProcessor.parse_nquads)
