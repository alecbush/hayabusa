// Go Fiber app for bench/xlang/run.py: same three routes as bench/python/common.py. GOMAXPROCS=2, one process.
package main

import (
	"bytes"
	"encoding/json"
	"html/template"
	"log"
	"strconv"

	"github.com/gofiber/fiber/v2"
)

type row struct {
	ID    int
	Name  string
	Price int
}

var page = template.Must(template.New("p").Parse(`<!doctype html><html><head><title>{{.Title}}</title></head><body><h1>{{.Title}}</h1><table>` +
	`{{range .Rows}}<tr><td>{{.ID}}</td><td>{{.Name}}</td><td>{{.Price}}</td></tr>{{end}}</table></body></html>`))

func main() {
	rows := make([]row, 20)
	for i := range rows {
		rows[i] = row{i + 1, "item" + strconv.Itoa(i+1), i + 1}
	}
	app := fiber.New(fiber.Config{DisableStartupMessage: true})
	app.Get("/text", func(c *fiber.Ctx) error { return c.SendString("Hello, World!") })
	app.Get("/json", func(c *fiber.Ctx) error {
		b, err := json.Marshal(map[string]string{"message": "Hello, World!"})
		if err != nil {
			return err
		}
		c.Set("Content-Type", "application/json")
		return c.Send(b)
	})
	app.Get("/html", func(c *fiber.Ctx) error {
		var buf bytes.Buffer
		if err := page.Execute(&buf, map[string]any{"Title": "Items", "Rows": rows}); err != nil {
			return err
		}
		c.Set("Content-Type", "text/html; charset=utf-8")
		return c.Send(buf.Bytes())
	})
	log.Fatal(app.Listen("127.0.0.1:8000"))
}

