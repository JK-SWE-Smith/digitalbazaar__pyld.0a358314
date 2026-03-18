"""
Context Resolver for managing remote contexts.

.. module:: context_resolver
  :synopsis: Creates a ContextResolver

.. moduleauthor:: Dave Longley
.. moduleauthor:: Gregg Kellogg <gregg@greggkellogg.net>
"""

from frozendict import frozendict

from c14n.Canonicalize import canonicalize
from pyld import iri_resolver, jsonld

from .resolved_context import ResolvedContext

MAX_CONTEXT_URLS = 10


class ContextResolver:
    """
    Resolves and caches remote contexts.
    """

    def __init__(self, shared_cache, document_loader):
        """
        Creates a ContextResolver.
        """
        # processor-specific RDF parsers
        self.per_op_cache = {}
        self.shared_cache = shared_cache
        self.document_loader = document_loader

    def resolve(self, active_ctx, context, base, cycles=None):
        """
        Resolve a context.

        :param active_ctx: the current active context.
        :param context: the context to resolve.
        :param base: the absolute URL to use for making url absolute.
        :param cycles: the maximum number of times to recusively fetch contexts.
          (default MAX_CONTEXT_URLS).
        """
        if cycles is None:
            cycles = set()

        # process `@context`
        if isinstance(context, (dict, frozendict)) and '@context' in context:
            context = context['@context']

        # context is one or more contexts
        if not isinstance(context, list):
            context = [context]

        # resolve each context in the array
        all_resolved = []
        for ctx in context:
            if isinstance(ctx, str):
                resolved = self._get(ctx)
                if not resolved:
                    resolved = self._resolve_remote_context(
                        active_ctx, ctx, base, cycles
                    )

                # add to output and continue
                if isinstance(resolved, list):
                    all_resolved.extend(resolved)
                else:
                    all_resolved.append(resolved)
            elif ctx is None or ctx is False:
                all_resolved.append(ResolvedContext(False))
            elif not isinstance(ctx, dict) and not isinstance(ctx, frozendict):
                raise jsonld.JsonLdError(
                    'Invalid JSON-LD syntax; @context must be an object.',
                    'jsonld.SyntaxError',
                    {'context': ctx},
                    code='invalid local context',
                )
            else:
                # context is an object, get/create `ResolvedContext` for it
                key = canonicalize(dict(ctx)).decode('UTF-8')
                resolved = self._get(key)
                if not resolved:
                    # create a new static `ResolvedContext` and cache it
                    resolved = ResolvedContext(ctx)
                    self._cache_resolved_context(key, resolved, 'static')
                all_resolved.append(resolved)

        return all_resolved

    def _get(self, key):
        resolved = self.per_op_cache.get(key)
        if not resolved:
            tag_map = self.shared_cache.get(key)
            if tag_map:
                resolved = tag_map.get('static')
                if resolved:
                    self.per_op_cache[key] = resolved
        return resolved

    def _cache_resolved_context(self, key, resolved, tag):
        self.per_op_cache[key] = resolved
        if tag:
            tag_map = self.shared_cache.get(key)
            if not tag_map:
                tag_map = {}
                self.shared_cache[key] = tag_map
            tag_map[tag] = resolved
        return resolved

    def _resolve_remote_context(self, active_ctx, url, base, cycles):
        # resolve relative URL and fetch context
        url = iri_resolver.resolve(url, base)
        context, remote_doc = self._fetch_context(active_ctx, url, cycles)

        # update base according to remote document and resolve any relative URLs
        base = remote_doc.get('documentUrl', url)
        self._resolve_context_urls(context, base)

        # resolve, cache, and return context
        resolved = self.resolve(active_ctx, context, base, cycles)
        self._cache_resolved_context(url, resolved, remote_doc.get('tag'))
        return resolved

    def _fetch_context(self, active_ctx, url, cycles):
        """Fetch a remote context.
    
        :param active_ctx: the current active context.
        :param url: the URL to fetch.
        :param cycles: a set of URLs already fetched in this resolution chain.
        :returns: a tuple of (context, remote_doc).
        """
        # Check for cycles to prevent infinite recursion
        if url in cycles:
            raise jsonld.JsonLdError(
                'Maximum context URLs reached.',
                'jsonld.ContextUrlError',
                {'url': url},
                code='context overflow'
            )
    
        # Add current URL to cycles
        cycles = cycles | {url}
    
        # Check if we've exceeded max context URLs
        if len(cycles) > MAX_CONTEXT_URLS:
            raise jsonld.JsonLdError(
                'Maximum context URLs reached.',
                'jsonld.ContextUrlError',
                {'url': url},
                code='context overflow'
            )
    
        # Fetch the document using the document loader
        remote_doc = self.document_loader(url)
    
        # Get the document
        doc = remote_doc.get('document')
    
        # If the document has a @context, use it; otherwise use the document itself
        if isinstance(doc, dict) and '@context' in doc:
            context = doc['@context']
        else:
            context = doc
    
        return context, remote_doc

    def _resolve_context_urls(self, context, base):
        """
        Resolve all relative `@context` URLs in the given context by inline
        replacing them with absolute URLs.

        :param context: the context.
        :param base: the base IRI to use to resolve relative IRIs.
        """
        if not isinstance(context, dict) and not isinstance(context, frozendict):
            return

        ctx = context.get('@context')

        if isinstance(ctx, str):
            context['@context'] = iri_resolver.resolve(ctx, base)
            return

        if isinstance(ctx, list):
            for num, element in enumerate(ctx):
                if isinstance(element, str):
                    ctx[num] = iri_resolver.resolve(element, base)
                elif isinstance(element, (dict, frozendict)):
                    self._resolve_context_urls({'@context': element}, base)
            return

        if not isinstance(ctx, dict) and not isinstance(ctx, frozendict):
            # no @context URLs can be found in non-object
            return

        # ctx is an object, resolve any context URLs in terms
        # (Iterate using keys() as items() returns a copy we can't modify)
        for _, definition in ctx.items():
            self._resolve_context_urls(definition, base)
