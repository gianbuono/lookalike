Third-party libraries, bundled at exact versions and served from Lookalike itself (never loaded from a CDN at run time):
`@solana/web3.js` 1.99.0 (VersionedTransaction only, for older wallet providers), `qrcode-generator` 2.0.4 (Solana Pay QR),
`@reown/appkit` + `@reown/appkit-adapter-solana` 2.0.0 (WalletConnect for phone wallets, loaded only when used).
Rebuilt with esbuild 0.24.0 from `package.json` here:
`npx esbuild <entry>.js --bundle --format=esm --platform=browser --minify --target=es2020 --define:process.env.NODE_ENV='"production"' --define:global=globalThis`
