/** three.js metaball renderer: droplets that really melt into each other like mercury. */
import {
  Color,
  Mesh,
  OrthographicCamera,
  PlaneGeometry,
  Scene,
  ShaderMaterial,
  Vector2,
  Vector3,
  WebGLRenderer,
} from "three";

import { BLOB_COUNT, type Blob } from "./moods";

const MAX_BLOBS = BLOB_COUNT;

const vertexShader = /* glsl */ `
  varying vec2 vUv;
  void main() {
    vUv = uv;
    gl_Position = vec4(position.xy, 0.0, 1.0);
  }
`;

const fragmentShader = /* glsl */ `
  precision highp float;
  uniform vec2 uRes;
  uniform vec3 uColor;
  uniform vec3 uBlobs[${MAX_BLOBS}];
  uniform vec2 uShape[${MAX_BLOBS}]; // (stretch, angle)
  varying vec2 vUv;
  void main() {
    vec2 p = (vUv - 0.5) * vec2(uRes.x / uRes.y, 1.0);
    p.y = -p.y;
    float field = 0.0;
    for (int i = 0; i < ${MAX_BLOBS}; i++) {
      vec3 b = uBlobs[i];
      vec2 sh = uShape[i];
      vec2 d = p - b.xy;
      // Into the blob's frame: long axis along its travel, area roughly preserved.
      float c = cos(sh.y), s = sin(sh.y);
      d = vec2(c * d.x + s * d.y, -s * d.x + c * d.y);
      d.x /= sh.x;
      d.y *= sqrt(sh.x);
      // (r/d)^3: lobes melt into one liquid body but keep their bulges and dents, and
      // drops stretch into a neck before they pinch off.
      float k = (b.z * b.z) / (dot(d, d) + 1e-6);
      field += k * sqrt(k);
    }
    // Clamp first: the field explodes near each centre, and its derivative would then
    // swamp the anti-aliasing band and punch holes in the middle of the droplets.
    float f = min(field, 2.0);
    float edge = clamp(fwidth(f), 1e-4, 0.35) * 1.2;
    float alpha = smoothstep(1.0 - edge, 1.0 + edge, f);
    gl_FragColor = vec4(uColor, alpha);
  }
`;

export class MetaballRenderer {
  private renderer: WebGLRenderer;
  private scene = new Scene();
  private camera = new OrthographicCamera(-1, 1, 1, -1, 0, 1);
  private material: ShaderMaterial;
  private blobUniform: Vector3[];
  private shapeUniform: Vector2[];

  constructor(canvas: HTMLCanvasElement, width: number, height: number) {
    this.renderer = new WebGLRenderer({ canvas, alpha: true, antialias: false, premultipliedAlpha: false });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    this.renderer.setSize(width, height, false);
    this.renderer.setClearColor(0x000000, 0);
    this.blobUniform = Array.from({ length: MAX_BLOBS }, () => new Vector3(0, 0, 0));
    this.shapeUniform = Array.from({ length: MAX_BLOBS }, () => new Vector2(1, 0));
    this.material = new ShaderMaterial({
      vertexShader,
      fragmentShader,
      transparent: true,
      depthTest: false,
      uniforms: {
        uRes: { value: [width, height] },
        uColor: { value: new Color(1, 1, 1) },
        uBlobs: { value: this.blobUniform },
        uShape: { value: this.shapeUniform },
      },
    });
    this.scene.add(new Mesh(new PlaneGeometry(2, 2), this.material));
  }

  setColor(css: string): void {
    const color = this.material.uniforms.uColor!.value as Color;
    try {
      color.setStyle(css || "#fff");
    } catch {
      color.set(1, 1, 1);
    }
  }

  render(blobs: Blob[]): void {
    for (let i = 0; i < MAX_BLOBS; i++) {
      const b = blobs[i];
      this.blobUniform[i]!.set(b?.x ?? 0, b?.y ?? 0, b?.r ?? 0);
      this.shapeUniform[i]!.set(Math.max(1, b?.s ?? 1), b?.a ?? 0);
    }
    this.renderer.render(this.scene, this.camera);
  }

  dispose(): void {
    this.material.dispose();
    this.renderer.dispose();
  }
}
