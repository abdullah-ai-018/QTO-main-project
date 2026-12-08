/** Shared by the server layout (before paint) and the theme switch (client). */
export const THEME_KEY = "protake-theme";

/** Runs in <head> before the page paints, so a dark user never sees a flash of the light theme. */
export const THEME_BOOT = `;try{var d=document.documentElement;d.dataset.theme="light";d.dataset.splash=sessionStorage.getItem("protake-splash")?"seen":"show";sessionStorage.setItem("protake-splash","1")}catch(e){}`;
