# Templates

`hayabusa.templates` is a small engine that compiles each template to Python code once. Template files live in the `templates/` folder next to your app.

```python
@app.get("/")
def home(c):
    return c.render("home.html", title="Home", posts=posts)
```

## Syntax

| Write | Meaning |
|---|---|
| `{{ expr }}` | output the value, HTML-escaped |
| `{{! expr }}` | output the value as it is, for HTML you trust |
| `{{ expr \| json }}` | output the value as JSON, safe inside `<script>` |
| `{% for x in xs %} ... {% end %}` | a loop |
| `{% if a %} ... {% elif b %} ... {% else %} ... {% end %}` | a condition |
| `{% include "nav.html" %}` | paste another file here |
| `{% extends "base.html" %}` | build on a parent template; must be the first tag |
| `{% block name %} ... {% endblock %}` | a region that a child template may replace |

Expressions and block headers are plain Python, so there is no second language to learn:

```html
<ul>
  {% for i, post in enumerate(posts, 1) %}
    <li class="{{ 'odd' if i % 2 else 'even' }}">
      {{ i }}. <a href="/posts/{{ post.id }}">{{ post.title.upper() }}</a>
      {% if post.tags %}<small>{{ ", ".join(post.tags) }}</small>{% end %}
    </li>
  {% end %}
</ul>
```

`{% end %}` closes any block. `{% endfor %}` and `{% endif %}` work too.

## Layouts

`base.html` defines the page and its replaceable regions:

```html
<!doctype html>
<html lang="en">
<head>
  <title>{% block title %}My site{% endblock %}</title>
</head>
<body>
  {% include "nav.html" %}
  <main>{% block content %}{% endblock %}</main>
</body>
</html>
```

A page extends it and fills the regions it wants to change:

```html
{% extends "base.html" %}
{% block title %}{{ post.title }}{% endblock %}
{% block content %}
  <h1>{{ post.title }}</h1>
  {{! post.body_html }}
{% endblock %}
```

A block the child does not mention keeps the parent's content. A child can itself be extended, and blocks may be nested. Text in a child template outside any block is ignored.

## Escaping

`{{ }}` escapes `<`, `>`, `&` and both quote characters, so values are safe in element content and in quoted attributes. Always quote attributes: `<a href="{{ url }}">`.

`{{! }}` does not escape. Use it only for HTML your own code produced.

Escaping does not make a value safe inside `<script>`, inside a `style`, or as a whole URL. To hand data to a script, use the `json` filter:

```html
<script>const posts = {{ posts | json }};</script>
```

`| json` writes the value as JSON with `<`, `>` and `&` turned into `\u` escapes, so a string such as `</script>` cannot end the script. Its output is for `<script>` only: in an attribute, use a plain `{{ }}` value instead. `json` is the only filter; any other `|` in an expression is Python's or.

## Trust

A template is code: its expressions run as Python with full access to the interpreter. Template *files* must come from you. Never build a template from text a user typed. Values you pass in are only data and are escaped on output.

## Reloading

In development (`hayabusa dev`, or `Hayabusa(debug=True)`) a template is re-read when its file, or a file it includes or extends, changes. In production each template is compiled once per worker.

## Using the engine directly

```python
from hayabusa.templates import Templates, template

render = template("<p>Hello {{ name }}</p>")      # from a string
render(name="Ann")                                 # "<p>Hello Ann</p>"

mail = Templates("emails")                         # any folder
body = mail.render("welcome.txt", user=user)

app.templates = Templates("/srv/shared/templates") # change the folder c.render() uses
```

Errors in a template (an unclosed block, a missing file, an include loop) raise `TemplateError` with the file name.
