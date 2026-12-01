# Vendored frontend assets

No CDN is used at runtime. These files are pinned copies of the published builds.

| File | Package | Version | License | SHA-256 (upstream file) |
|---|---|---|---|---|
| `htmx.min.js` | htmx.org | 2.0.4 | 0BSD | `e209dda5c8235479f3166defc7750e1dbcd5a5c1808b7792fc2e6733768fb447` |
| `chart.umd.min.js` | chart.js | 4.4.7 | MIT | `206b6e8bb00fc7bba2c7ee80ca41db3e9e05ba7be0aa35abeba9cfd5357f5d0e` |

The only local change: the trailing `sourceMappingURL` comment of `chart.umd.min.js` is removed,
because the source map is not shipped.
