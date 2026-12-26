import "@fontsource-variable/hanken-grotesk";
import "./globals.css";
import { Shell } from "@/components/Shell";

export const metadata = { title: "FinAgent Intelligence", description: "Payment investigations by AI agents, on synthetic data" };

// Apply a saved theme before paint (no flash).
const themeScript = `try{var t=localStorage.getItem("theme");if(t)document.documentElement.setAttribute("data-theme",t)}catch(e){}`;

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" suppressHydrationWarning>
      <head><script dangerouslySetInnerHTML={{ __html: themeScript }} /></head>
      <body><Shell>{children}</Shell></body>
    </html>
  );
}
