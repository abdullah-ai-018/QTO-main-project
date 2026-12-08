/** Shared by the server layout (before paint) and the theme switch (client). */
export const THEME_KEY = "protake-theme";

/** Runs in <head> before the page paints, so a dark user never sees a flash of the light theme. */
export const THEME_BOOT = `try{var t=localStorage.getItem("${THEME_KEY}");document.documentElement.dataset.theme=t==="light"?"light":"dark"}catch(e){document.documentElement.dataset.theme="dark"}`
  // The loading screen plays once per browser session: later page loads skip it.
  + `;try{var d=document.documentElement;d.dataset.splash=sessionStorage.getItem("protake-splash")?"seen":"show";sessionStorage.setItem("protake-splash","1")}catch(e){}`;
