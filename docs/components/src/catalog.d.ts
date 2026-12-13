declare module "virtual:component-gallery" {
  export type Prop = {
    name: string;
    type: string;
    values: string;
    required: boolean;
    description: string;
    inherited: boolean;
  };

  export type ComponentEntry = {
    name: string;
    group: string;
    example: string;
    source: string;
    description: string;
    props: Prop[];
  };

  export const components: ComponentEntry[];
}
