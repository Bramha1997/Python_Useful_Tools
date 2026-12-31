from playwright.sync_api import sync_playwright
import pandas as pd
from rich.console import Console
from rich.table import Table

console = Console()

# Search Flipkart directly via URL (e.g., laptops)
search_url = "https://flipkart.com"
console.print(f"[bold cyan]Opening Flipkart search page with Playwright...[/bold cyan]")

products = []

with sync_playwright() as p:
    # Launch a real Chromium browser
    browser = p.chromium.launch(headless=True)
    page = browser.new_page()
    page.goto(search_url, timeout=60000)
    
    # Wait for product price elements (₹) to render on the page
    page.wait_for_selector("div:has-text('₹')", timeout=15000)

    # Extract product links that contain prices
    cards = page.locator("a[href*='/p/']").all()
    
    seen_titles = set()
    for card in cards:
        text_lines = [line.strip() for line in card.inner_text().split("\n") if line.strip()]
        # Find title and price line starting with ₹
        price_lines = [line for line in text_lines if line.startswith("₹")]
        
        if len(text_lines) >= 2 and price_lines:
            title = text_lines[0]
            # Clean price (e.g., '₹45,990' -> 45990)
            raw_price = price_lines[0].replace("₹", "").replace(",", "").strip()
            
            if title not in seen_titles and raw_price.isdigit():
                seen_titles.add(title)
                products.append({
                    "Product": title[:40] + ("..." if len(title) > 40 else ""),
                    "Price (INR)": int(raw_price)
                })
        if len(products) >= 8:
            break

    browser.close()

# Save to Excel and display with Rich
if products:
    df = pd.DataFrame(products)
    df.to_excel("flipkart_laptops.xlsx", index=False)
    
    table = Table(title="Flipkart Laptop Prices")
    table.add_column("Product", style="cyan")
    table.add_column("Price (₹)", justify="right", style="green")
    
    for _, row in df.iterrows():
        table.add_row(row["Product"], f"₹{row['Price (INR)']:,}")
        
    console.print(table)
    console.print("\n[bold green]Saved to 'flipkart_laptops.xlsx'![/bold green]")
else:
    console.print("[bold red]No products extracted—Flipkart may have shown a login popup or captcha.[/bold red]")
