import igv from "igv";

// H-97: the genome browser's entry. Only `genome-browser.ts` imports this,
// dynamically, so igv.js and the licence below land in their own chunk (the
// comment rides on the exported statement; a bare re-export would drop it).
export default igv;

/*!
 * igv.js 3.8.10 (npm `igv`, pinned exactly in frontend/package.json)
 * https://registry.npmjs.org/igv/-/igv-3.8.10.tgz
 * integrity sha512-foqT9SJHoKvVXl7euYUsOy7XMs1nTrPeJMQbGRp7qWU7a6HzF345FER/nHUTdsL5cumaoAe19gDmJYsEHO08rw==
 * Bundles DOMPurify (Apache-2.0 / MPL-2.0) and pako (MIT AND Zlib); their own
 * licence headers are kept in this chunk.
 *
 * The MIT License (MIT)
 *
 * Copyright (c) 2014-2025 Broad Institute of MIT and Harvard, Regents of the University of California
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in
 * all copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
 * THE SOFTWARE.
 */
export const IGV_NOTICE = "igv.js 3.8.10, MIT License, (c) 2014-2025 Broad Institute of MIT and Harvard, Regents of the University of California";
